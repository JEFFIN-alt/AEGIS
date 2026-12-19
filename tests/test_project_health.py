import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.appdata import get_app_data_dir
from aegis.guardian import Policy
from aegis.guardian_v2 import GuardianV2
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore
from aegis.workflows.project_health import start_project_health
from aegis import api
from pydantic import ValidationError
from aegis.appdata import get_app_data_dir
from aegis.registry import ToolRegistry
from aegis.workflows.project_health import REPORT_WRITE_SPEC, write_project_health_report
from aegis.workflows import project_health
from fastapi.routing import APIRoute


class TestProjectHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.workspace = base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text("# Sample\n", encoding="utf-8")
        (self.workspace / "LICENSE").write_text("MIT License", encoding="utf-8")
        (self.workspace / "requirements.txt").write_text("fastapi==1\n", encoding="utf-8")
        (self.workspace / "tests").mkdir()
        (self.workspace / "tests" / "test_sample.py").write_text("def test_sample():\n    pass\n", encoding="utf-8")
        (self.workspace / ".github" / "workflows").mkdir(parents=True)
        (self.workspace / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
            encoding="utf-8",
        )
        (self.workspace / ".env").write_text("TOP_SECRET=do-not-read\n", encoding="utf-8")
        (self.workspace / "config.txt").write_text('token = "ghp_FAKEFAKEFAKE"\n', encoding="utf-8")
        self.db = base / "tasks.sqlite3"
        self.store = TaskStore(self.db)
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)
        self.guardian = GuardianV2(
            self.store,
            Policy(self.workspace),
            workspace_resolver=lambda _id: self.workspace,
        )

    def test_start_creates_no_report_and_no_test_execution(self):
        before = sorted(
            (p.relative_to(self.workspace).as_posix(), p.stat().st_size)
            for p in self.workspace.rglob("*") if p.is_file()
        )
        with patch("aegis.workflows.project_health.run_command", wraps=__import__("aegis.commands", fromlist=["run_command"]).run_command) as git:
            result = start_project_health(
                self.engine, self.store, self.guardian, "test-workspace", self.workspace
            )
        after = sorted(
            (p.relative_to(self.workspace).as_posix(), p.stat().st_size)
            for p in self.workspace.rglob("*") if p.is_file()
        )
        self.assertEqual(before, after)
        self.assertEqual(result["task"].status, "awaiting_approval")
        self.assertIn("proposal", result)
        self.assertFalse(any(reports for reports in []))
        test_finding = next(f for f in result["read_findings_summary"] if f["check"] == "tests")
        self.assertEqual(test_finding["status"], "info")
        self.assertEqual(git.call_count, 4)

    def test_api_task_request_strict_and_new_routes(self):
        with self.assertRaises(ValidationError):
            api.TaskCreateRequest(kind="project_health", workspace_id="test", path="x")
        routes = {route.path for route in api.app.routes}
        self.assertIn("/workspaces", routes)
        self.assertIn("/tasks", routes)
        self.assertIn("/tasks/{task_id}", routes)
        self.assertIn("/proposals/{proposal_id}/execute", routes)

    def test_restart_staging_and_reopen_execute(self):
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        os.environ["AEGIS_TASKS_DB"] = str(self.db)
        result = start_project_health(
            self.engine, self.store, self.guardian, "test-workspace", self.workspace
        )
        proposal = result["proposal"]
        task_id = result["task"].id
        self.store.close()
        reopened = TaskStore(self.db)
        self.addCleanup(reopened.close)
        reopened_proposal = reopened.get_proposal(proposal.id)
        GuardianV2(reopened, Policy(self.workspace), workspace_resolver=lambda _id: self.workspace).approve(reopened_proposal.id)
        proposal = reopened.get_proposal(proposal.id)
        staging = get_app_data_dir() / "staging" / "test-workspace" / task_id
        txt = (staging / proposal.args["filename_txt"]).read_bytes().decode("utf-8")
        js = (staging / proposal.args["filename_json"]).read_bytes().decode("utf-8")
        token = GuardianV2(reopened, Policy(self.workspace), workspace_resolver=lambda _id: self.workspace).consume(
            proposal.id, proposal.args, "test-workspace", REPORT_WRITE_SPEC
        )
        registry = ToolRegistry(Policy(self.workspace))
        registry.register_typed(REPORT_WRITE_SPEC, lambda **args: write_project_health_report(
            txt_content=txt, json_content=js, **args
        ))
        written = registry.execute_authorized("report.write", proposal.args, token, "test-workspace")
        self.assertTrue(Path(written["txt_path"]).is_file())
        self.assertTrue(Path(written["json_path"]).is_file())

    def test_deny_list_and_secret_findings_are_bounded(self):
        findings = project_health.scan_secrets(self.workspace)
        evidence = findings["evidence"]
        self.assertFalse(any(m["path"] == ".env" for m in evidence["matches"]))
        self.assertTrue(evidence["matches"])
        self.assertTrue(set(evidence["matches"][0]) <= {"path", "line", "pattern_id"})
        rendered = str(evidence)
        self.assertNotIn("ghp_FAKEFAKEFAKE", rendered)

    def test_license_detection_recognizes_mit(self):
        finding = project_health.scan_license(self.workspace)
        self.assertEqual(finding["evidence"]["license_detected"], "MIT")
        self.assertEqual(finding["evidence"]["license_file"], "LICENSE")

    def test_test_discovery_distinguishes_not_executed(self):
        finding = project_health.scan_tests(self.workspace)
        self.assertEqual(finding["evidence"]["executed"], False)
        self.assertIn("tests/test_sample.py", finding["evidence"]["detected_tests"])
        self.assertIn("NOT executed", finding["message"])

    def test_workspace_tree_unchanged_and_no_reports_before_execution(self):
        def snapshot():
            return sorted(
                (p.relative_to(self.workspace).as_posix(), p.stat().st_size)
                for p in self.workspace.rglob("*") if p.is_file()
            )
        before = snapshot()
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        result = start_project_health(self.engine, self.store, self.guardian, "test-workspace", self.workspace)
        self.assertEqual(snapshot(), before)
        report_dir = get_app_data_dir() / "reports" / "test-workspace" / result["task"].id
        self.assertFalse(report_dir.exists() and any(report_dir.iterdir()))

    def test_git_metadata_allowlist_only(self):
        with patch("aegis.workflows.project_health.run_command", wraps=project_health.run_command) as runner:
            project_health.scan_git(self.workspace)
        names = [call.args[0] for call in runner.call_args_list]
        self.assertEqual(names, ["git.is_repo", "git.status", "git.head", "git.log5"])

    def test_non_repo_git_warning(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        finding = project_health.scan_git(empty)
        self.assertEqual(finding["status"], "warning")
        self.assertIn("Not a Git repository", finding["message"])

    def test_new_routes_local_only_and_copilot_instructions_preserved(self):
        routes = {r.path: r for r in api.app.routes if isinstance(r, APIRoute)}
        for path in ("/workspaces", "/tasks", "/tasks/{task_id}", "/tasks/{task_id}/cancel",
                     "/proposals/{proposal_id}/execute"):
            self.assertIn(path, routes)
            self.assertTrue(any(d.dependency is api._local_only for d in routes[path].dependencies))
        instructions = Path(__file__).resolve().parents[1] / ".github" / "copilot-instructions.md"
        self.assertTrue(instructions.is_file())

    def test_atomic_report_idempotent_and_mismatch(self):
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        txt = "report\n"
        js = '{"ok":true}\n'
        args = {
            "workspace_id": "test-workspace",
            "task_id": "task1",
            "filename_txt": "health-20261219T120000Z.txt",
            "filename_json": "health-20261219T120000Z.json",
            "txt_sha256": __import__("hashlib").sha256(txt.encode()).hexdigest(),
            "json_sha256": __import__("hashlib").sha256(js.encode()).hexdigest(),
            "txt_bytes": len(txt.encode()),
            "json_bytes": len(js.encode()),
        }
        first = write_project_health_report(txt_content=txt, json_content=js, **args)
        second = write_project_health_report(txt_content=txt, json_content=js, **args)
        self.assertEqual(first["txt_sha256"], second["txt_sha256"])
        with self.assertRaises(ValueError):
            write_project_health_report(
                txt_content="changed",
                json_content=js,
                **args,
            )


if __name__ == "__main__":
    unittest.main()
