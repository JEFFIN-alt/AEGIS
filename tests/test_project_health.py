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


if __name__ == "__main__":
    unittest.main()
