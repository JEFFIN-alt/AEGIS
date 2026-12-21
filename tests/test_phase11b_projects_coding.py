"""Phase 11B E2E tests for Projects Dashboard, Coding Workspace, and controlled patches."""

import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from aegis.api import app
from aegis.gateway.base import GatewayUnavailable, ProviderInfo
from test_chat import request


def _get(path: str) -> tuple[int, dict]:
    parts = urlsplit(path)
    scope = {
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "type": "http",
        "http_version": "1.1",
        "scheme": "http",
        "method": "GET",
        "path": parts.path,
        "query_string": parts.query.encode("utf-8"),
        "client": ("127.0.0.1", 8001),
        "server": ("127.0.0.1", 8000),
        "headers": [(b"host", b"127.0.0.1:8000"), (b"accept", b"application/json")],
    }
    events = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(event):
        events.append(event)

    asyncio.run(app(scope, receive, send))
    raw = b"".join(event.get("body", b"") for event in events)
    return events[0]["status"], json.loads(raw)


def _post(path: str, payload: dict) -> tuple[int, dict]:
    status, body = request(path, payload)
    if isinstance(body, (bytes, bytearray)):
        body = json.loads(body)
    return status, body


class _FakeRouter:
    def __init__(self, decision=None, error=None, provider=None):
        self.decision = decision
        self.error = error
        self.provider = provider or ProviderInfo("test-local", "llama_cpp", "qwen-test")
        self.calls = []

    def call(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if self.error is not None:
            raise self.error
        return self.decision, self.provider


class TestPhase11BProjectsAndCoding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.workspace = self.base / "repo"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
        (self.workspace / "LICENSE").write_text("MIT License\n", encoding="utf-8")
        (self.workspace / "app.py").write_text(
            "def greet(name: str) -> str:\n    return f'hello {name}'\n",
            encoding="utf-8",
        )
        (self.workspace / "bad.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
        (self.workspace / "risky.py").write_text(
            "# TODO: review this\nresult = eval('1+1')\n",
            encoding="utf-8",
        )
        (self.workspace / "binary.bin").write_bytes(b"\x00\x01\x02\x03")
        (self.workspace / ".env.local").write_text("SECRET_KEY=do_not_expose_value\n", encoding="utf-8")
        (self.workspace / "credentials.json").write_text('{"token":"nope"}\n', encoding="utf-8")
        (self.workspace / "secrets.json").write_text('{"k":"v"}\n', encoding="utf-8")
        sub = self.workspace / "pkg"
        sub.mkdir()
        (sub / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")

        self.non_git = self.base / "nongit"
        self.non_git.mkdir()
        (self.non_git / "notes.txt").write_text("hello\n", encoding="utf-8")

        self.outside = self.base / "outside.txt"
        self.outside.write_text("OUTSIDE_SECRET\n", encoding="utf-8")

        # Initialize disposable git repository.
        subprocess.run(["git", "-C", str(self.workspace), "init"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "-C", str(self.workspace), "add", "README.md", "LICENSE", "app.py", "pkg/helper.py"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(
            ["git", "-C", str(self.workspace), "-c", "user.name=AEGIS Test",
             "-c", "user.email=test@example.invalid", "commit", "-m", "initial commit"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        # Leave one modified file and untracked files.
        (self.workspace / "README.md").write_text("# Demo Repo\nUpdated line.\n", encoding="utf-8")

        self.appdata = self.base / "appdata"
        self.appdata.mkdir()
        self.workspaces_file = self.base / "workspaces.toml"
        self.workspaces_file.write_text(
            f'[[workspaces]]\nid = "demo"\ndescription = "Disposable git repo"\npath = "{self.workspace.as_posix()}"\n'
            f'[[workspaces]]\nid = "plain"\ndescription = "Non-git folder"\npath = "{self.non_git.as_posix()}"\n',
            encoding="utf-8",
        )
        env = patch.dict(os.environ, {
            "AEGIS_WORKSPACE": str(self.workspace),
            "AEGIS_DATA_DIR": str(self.appdata),
            "AEGIS_TASKS_DB": str(self.appdata / "tasks.sqlite3"),
            "AEGIS_WORKSPACES_FILE": str(self.workspaces_file),
        })
        env.start()
        self.addCleanup(env.stop)

    # ------------------------------------------------------------------
    # Workflow 1: Projects Dashboard & Project Health Report Viewer
    # ------------------------------------------------------------------

    def test_workflow1_projects_overview_health_report_and_tamper_check(self):
        status, ov = _get("/workspaces/demo/overview")
        self.assertEqual(status, 200, ov)
        self.assertEqual(ov["workspace_id"], "demo")
        self.assertEqual(ov["task_counts"]["total"], 0)
        self.assertIsNone(ov["latest_project_health"])

        status, created = _post("/tasks", {
            "kind": "project_health", "workspace_id": "demo", "inputs": {"model_summary": False},
        })
        self.assertEqual(status, 200, created)
        task_id = created["task_id"]
        proposal_id = created["proposal"]["proposal_id"]

        # No report exists before approval & execution.
        status, missing = _get(f"/tasks/{task_id}/report")
        self.assertEqual(status, 404, missing)

        status, ov_pending = _get("/workspaces/demo/overview")
        self.assertEqual(status, 200)
        self.assertEqual(ov_pending["pending_approval_count"], 1)
        self.assertEqual(ov_pending["latest_project_health"]["status"], "awaiting_approval")
        self.assertFalse(ov_pending["latest_project_health"]["has_report"])

        status, approved = _post(f"/proposals/{proposal_id}/approve", {"confirm_destructive": False})
        self.assertEqual(status, 200, approved)
        status, executed = _post(f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 200, executed)

        status, report_payload = _get(f"/tasks/{task_id}/report")
        self.assertEqual(status, 200, report_payload)
        self.assertTrue(report_payload["verified"])
        self.assertFalse(report_payload["report"]["tests_executed"])
        self.assertFalse(report_payload["report"]["model_used"])
        checks = {item["check"] for item in report_payload["report"]["findings"]}
        self.assertEqual(
            checks,
            {"structure", "docs", "license", "dependencies", "ci", "tests", "large_files", "secrets", "git"},
        )
        # Never leak raw .env.local contents into the report.
        self.assertNotIn("do_not_expose_value", json.dumps(report_payload))

        status, detail = _get(f"/tasks/{task_id}")
        self.assertEqual(status, 200)
        self.assertTrue(isinstance(detail.get("events"), list) and len(detail["events"]) > 0)
        self.assertEqual(detail["proposals"][0]["tool_name"], "report.write")
        self.assertEqual(detail["proposals"][0]["status"], "consumed")

        status, ov_done = _get("/workspaces/demo/overview")
        self.assertEqual(status, 200)
        self.assertTrue(ov_done["latest_project_health"]["has_report"])
        self.assertTrue(ov_done["latest_project_health"]["verified"])
        self.assertEqual(ov_done["pending_approval_count"], 0)

        # Tampering with persisted report must fail SHA-256 verification.
        report_file = Path(executed["files"]["json_path"])
        report_file.write_text(report_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
        status, tampered = _get(f"/tasks/{task_id}/report")
        self.assertEqual(status, 409, tampered)

    # ------------------------------------------------------------------
    # Workflow 2: Repository exploration, confinement & Coding Assistant
    # ------------------------------------------------------------------

    def test_workflow2_repo_overview_file_explorer_and_confinement(self):
        status, repo = _get("/workspaces/demo/repo")
        self.assertEqual(status, 200, repo)
        self.assertTrue(repo["is_repo"])
        self.assertTrue(bool(repo["branch"]))
        self.assertTrue(bool(repo["head"]))
        self.assertTrue(repo["dirty"])
        self.assertIn("README.md", repo["modified"])
        self.assertTrue(len(repo["log5"]) >= 1)

        status, plain = _get("/workspaces/plain/repo")
        self.assertEqual(status, 200, plain)
        self.assertFalse(plain["is_repo"])
        self.assertIn("not a git repository", plain["warning"].lower())

        status, listing = _get("/workspaces/demo/files")
        self.assertEqual(status, 200, listing)
        names = [e["name"] for e in listing["entries"]]
        self.assertIn("pkg", names)
        self.assertIn("app.py", names)
        self.assertEqual(listing["entries"][0]["kind"], "dir")
        for forbidden in (".git", ".env.local", "credentials.json", "secrets.json"):
            self.assertNotIn(forbidden, names)
        self.assertGreaterEqual(listing["excluded_count"], 3)

        status, sub = _get("/workspaces/demo/files?path=pkg")
        self.assertEqual(status, 200, sub)
        self.assertEqual(sub["parent"], "")
        self.assertEqual(sub["entries"][0]["path"], "pkg/helper.py")

        status, fdata = _get("/workspaces/demo/file?path=app.py")
        self.assertEqual(status, 200, fdata)
        self.assertIn("def greet", fdata["content"])
        self.assertFalse(fdata["truncated"])
        self.assertEqual(
            fdata["sha256"],
            hashlib.sha256((self.workspace / "app.py").read_bytes()).hexdigest(),
        )

        # Traversal, sensitive files, binary files rejected.
        for bad_path in (
            "../outside.txt",
            "pkg/../../outside.txt",
            ".env.local",
            "credentials.json",
            "secrets.json",
            "binary.bin",
            "/etc/passwd",
        ):
            status, body = _get(f"/workspaces/demo/file?path={bad_path}")
            self.assertEqual(status, 422, (bad_path, body))

    def test_workflow2_coding_assistant_provenance_and_offline_honesty(self):
        fake = _FakeRouter(decision={"answer": "greet formats a greeting string."})
        with patch("aegis.api.get_local_router", return_value=fake):
            status, body = _post("/coding/assist", {
                "workspace_id": "demo",
                "prompt": "Explain this file.",
                "path": "app.py",
                "mode": "local_only",
            })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["model_used"])
        self.assertEqual(body["provider_id"], "test-local")
        self.assertEqual(body["model"], "qwen-test")
        self.assertEqual(body["file_context"]["path"], "app.py")
        self.assertIn("greet", body["message"])

        offline = _FakeRouter(error=GatewayUnavailable("No eligible provider"))
        with patch("aegis.api.get_local_router", return_value=offline):
            status, body = _post("/coding/assist", {
                "workspace_id": "demo",
                "prompt": "Explain this repo.",
                "mode": "local_only",
            })
        self.assertEqual(status, 503, body)
        self.assertIn("unavailable", body["detail"].lower())

        # Extra inline approved field rejected.
        status, body = _post("/coding/assist", {
            "workspace_id": "demo",
            "prompt": "Explain.",
            "approved": True,
        })
        self.assertEqual(status, 422, body)

    # ------------------------------------------------------------------
    # Workflow 3: Code analysis & read-only implementation planning
    # ------------------------------------------------------------------

    def test_workflow3_analysis_and_plan_never_modify_files(self):
        before_hash = hashlib.sha256((self.workspace / "app.py").read_bytes()).hexdigest()

        status, analysis = _post("/tasks", {
            "kind": "coding_analysis",
            "workspace_id": "demo",
            "inputs": {
                "prompt": "Inspect errors and eval",
                "use_model": True,
                "stacktrace": 'Traceback (most recent call last):\n  File "app.py", line 2, in greet\nNameError: boom\n',
            },
        })
        self.assertEqual(status, 200, analysis)
        self.assertEqual(analysis["status"], "completed")
        self.assertFalse(analysis["model_used"])
        self.assertTrue(any(e["path"] == "bad.py" for e in analysis["findings"]["syntax_errors"]))
        self.assertTrue(any(s["path"] == "risky.py" for s in analysis["findings"]["suspicious"]))
        self.assertGreaterEqual(analysis["findings"]["todo_count"], 1)
        self.assertEqual(analysis["findings"]["stacktrace"]["exception"]["type"], "NameError")

        plan_payload = {
            "objective": "Add input validation to greet",
            "current_understanding": "greet currently interpolates name directly.",
            "proposed_changes": ["Strip and validate name is non-empty."],
            "affected_files": ["app.py"],
            "steps": ["Update greet", "Add unit test"],
            "risks": ["Empty name callers may receive ValueError"],
            "tests_required": ["Test empty and normal names"],
            "verification_criteria": ["All tests pass and SHA-256 verified"],
        }
        with patch("aegis.api.get_local_router", return_value=_FakeRouter(decision=plan_payload)):
            status, planned = _post("/coding/plan", {
                "workspace_id": "demo",
                "objective": "Add input validation to greet",
                "path": "app.py",
                "mode": "local_only",
            })
        self.assertEqual(status, 200, planned)
        self.assertTrue(planned["model_used"])
        self.assertEqual(planned["plan"]["affected_files"], ["app.py"])
        self.assertIn("no files were modified", planned["notice"].lower())

        with patch("aegis.api.get_local_router", return_value=_FakeRouter(error=GatewayUnavailable("offline"))):
            status, err = _post("/coding/plan", {
                "workspace_id": "demo",
                "objective": "Add validation",
                "mode": "local_only",
            })
        self.assertEqual(status, 503, err)

        status, extra = _post("/coding/plan", {
            "workspace_id": "demo", "objective": "X", "approved": True,
        })
        self.assertEqual(status, 422, extra)

        after_hash = hashlib.sha256((self.workspace / "app.py").read_bytes()).hexdigest()
        self.assertEqual(before_hash, after_hash)

    # ------------------------------------------------------------------
    # Workflow 4: Controlled patch preview, reject, approve, execute, drift
    # ------------------------------------------------------------------

    def test_workflow4_patch_preview_reject_approve_execute_and_drift(self):
        target = self.workspace / "app.py"
        original_text = target.read_text(encoding="utf-8")
        original_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        updated_text = "def greet(name: str) -> str:\n    return f'hi {name.strip()}'\n"

        # Preview diff does not create a task or modify file.
        status, preview = _post("/coding/patch/preview", {
            "workspace_id": "demo", "path": "app.py", "new_content": updated_text,
        })
        self.assertEqual(status, 200, preview)
        self.assertTrue(preview["syntax_ok"])
        self.assertEqual(preview["old_sha256"], original_sha)
        self.assertIn("-    return f'hello {name}'", preview["diff"])
        self.assertIn("+    return f'hi {name.strip()}'", preview["diff"])
        self.assertEqual(target.read_text(encoding="utf-8"), original_text)

        # Invalid Python syntax flagged in preview.
        status, bad_prev = _post("/coding/patch/preview", {
            "workspace_id": "demo", "path": "app.py", "new_content": "def oops(:\n",
        })
        self.assertEqual(status, 200, bad_prev)
        self.assertFalse(bad_prev["syntax_ok"])
        self.assertTrue(bool(bad_prev["syntax_error"]))

        # Traversal & extra approved field rejected.
        status, bad = _post("/coding/patch/preview", {
            "workspace_id": "demo", "path": "../outside.txt", "new_content": "x",
        })
        self.assertEqual(status, 422, bad)
        status, bad = _post("/coding/patch/preview", {
            "workspace_id": "demo", "path": "app.py", "new_content": "x", "approved": True,
        })
        self.assertEqual(status, 422, bad)

        # Proposal 1: Reject — file unchanged & cannot execute.
        status, p1 = _post("/tasks", {
            "kind": "coding_patch",
            "workspace_id": "demo",
            "inputs": {
                "path": "app.py",
                "new_content": updated_text,
                "expected_old_sha256": original_sha,
                "reason": "Change greeting",
            },
        })
        self.assertEqual(status, 200, p1)
        pid1 = p1["proposal"]["proposal_id"]
        status, prop1 = _get(f"/proposals/{pid1}")
        self.assertEqual(status, 200, prop1)
        self.assertTrue(prop1["patch_preview"]["old_sha256_matches"])
        status, rej = _post(f"/proposals/{pid1}/reject", {})
        self.assertEqual(status, 200, rej)
        self.assertEqual(rej["status"], "rejected")
        status, blocked_exec = _post(f"/proposals/{pid1}/execute", {})
        self.assertEqual(status, 409, blocked_exec)
        self.assertEqual(target.read_text(encoding="utf-8"), original_text)
        # Cancel rejected task so the workspace is free for the next proposal.
        status, cancelled = _post(f"/tasks/{p1['task_id']}/cancel", {})
        self.assertEqual(status, 200, cancelled)
        self.assertEqual(cancelled["status"], "cancelled")

        # Proposal 2: Approve -> file still unchanged -> Execute -> verified -> replay rejected.
        status, p2 = _post("/tasks", {
            "kind": "coding_patch",
            "workspace_id": "demo",
            "inputs": {
                "path": "app.py",
                "new_content": updated_text,
                "expected_old_sha256": original_sha,
                "reason": "Apply greeting update",
            },
        })
        self.assertEqual(status, 200, p2)
        tid2 = p2["task_id"]
        pid2 = p2["proposal"]["proposal_id"]
        status, app2 = _post(f"/proposals/{pid2}/approve", {"confirm_destructive": False})
        self.assertEqual(status, 200, app2)
        self.assertEqual(target.read_text(encoding="utf-8"), original_text)

        status, exe2 = _post(f"/proposals/{pid2}/execute", {})
        self.assertEqual(status, 200, exe2)
        self.assertEqual(target.read_text(encoding="utf-8"), updated_text)
        self.assertIn("git_checkpoint", exe2)

        status, detail2 = _get(f"/tasks/{tid2}")
        self.assertEqual(status, 200)
        self.assertEqual(detail2["task"]["status"], "completed")
        self.assertEqual(detail2["proposals"][0]["status"], "consumed")
        self.assertEqual(detail2["run_receipt"]["workflow"], "coding_patch")
        self.assertGreaterEqual(len(detail2["events"]), 1)

        status, replay = _post(f"/proposals/{pid2}/execute", {})
        self.assertEqual(status, 409, replay)

        # Proposal 3: External SHA-256 drift blocks execution.
        sha_after_p2 = hashlib.sha256(target.read_bytes()).hexdigest()
        status, p3 = _post("/tasks", {
            "kind": "coding_patch",
            "workspace_id": "demo",
            "inputs": {
                "path": "app.py",
                "new_content": updated_text + "# proposed\n",
                "expected_old_sha256": sha_after_p2,
                "reason": "Drift check",
            },
        })
        self.assertEqual(status, 200, p3)
        pid3 = p3["proposal"]["proposal_id"]
        _post(f"/proposals/{pid3}/approve", {"confirm_destructive": False})
        external_text = updated_text + "# external edit\n"
        target.write_text(external_text, encoding="utf-8")

        status, prop3 = _get(f"/proposals/{pid3}")
        self.assertEqual(status, 200)
        self.assertFalse(prop3["patch_preview"]["old_sha256_matches"])
        status, drift_exec = _post(f"/proposals/{pid3}/execute", {})
        self.assertEqual(status, 409, drift_exec)
        self.assertEqual(target.read_text(encoding="utf-8"), external_text)

    # ------------------------------------------------------------------
    # UI shell & security asset checks
    # ------------------------------------------------------------------

    def test_ui_assets_expose_phase11b_views_safely(self):
        status, html_raw = request("/")
        self.assertEqual(status, 200)
        html = html_raw.decode("utf-8")
        for marker in (
            'id="view-projects"',
            'id="view-coding"',
            'id="projReportViewer"',
            'id="repoOverviewPanel"',
            'id="codeViewer"',
            'id="assistForm"',
            'id="analysisForm"',
            'id="planForm"',
            'id="patchEditor"',
            'id="patchLifecyclePanel"',
            'id="themeToggle"',
        ):
            self.assertIn(marker, html)
        self.assertNotIn("Projects <span class=\"soon\">Soon</span>", html)
        self.assertNotIn("Coding <span class=\"soon\">Soon</span>", html)
        self.assertNotIn("create document", html.casefold())
        self.assertNotIn("/studio/create", html)

        status, js_raw = request("/ui.js")
        self.assertEqual(status, 200)
        js = js_raw.decode("utf-8")
        self.assertNotIn("innerHTML", js)
        for endpoint in (
            "/overview",
            "/report",
            "/repo",
            "/files",
            "/file?path=",
            "/coding/assist",
            "/coding/plan",
            "/coding/patch/preview",
            "/proposals/",
        ):
            self.assertIn(endpoint, js)
        for blocked in (
            "/research/report", "/research/fetch", "/research/multi_report",
            "/documents/index", "/demo/funding", "/agent/run", "/studio/create",
        ):
            self.assertNotIn(blocked, js)


if __name__ == "__main__":
    unittest.main()
