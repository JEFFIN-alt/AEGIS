"""Phase 11A UI assets and API lifecycle integration checks."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_chat import request


class TestPhase11UIApi(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text(
            "AEGIS Phase 11A dashboard integration workspace.\n", encoding="utf-8"
        )
        (self.workspace / "LICENSE").write_text("MIT\n", encoding="utf-8")
        self.appdata = self.base / "appdata"
        self.appdata.mkdir()
        self.workspaces_file = self.base / "workspaces.toml"
        self.workspaces_file.write_text(
            f'[[workspaces]]\nid = "demo"\npath = "{self.workspace.as_posix()}"\n',
            encoding="utf-8",
        )
        environment = patch.dict(os.environ, {
            "AEGIS_WORKSPACE": str(self.workspace),
            "AEGIS_DATA_DIR": str(self.appdata),
            "AEGIS_TASKS_DB": str(self.appdata / "tasks.sqlite3"),
            "AEGIS_WORKSPACES_FILE": str(self.workspaces_file),
        })
        environment.start()
        self.addCleanup(environment.stop)

    def test_unified_shell_contains_only_supported_11a_sections(self):
        status, raw = request("/")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        for label in ("Home", "Chat", "Settings", "Advanced", "Tasks &amp; Approvals", "Legacy Studio"):
            self.assertIn(label, html)
        self.assertNotIn("create document", html.casefold())
        self.assertNotIn("/studio/create", html)
        for label in ("Projects", "Coding", "Check my project", "Explain a file", "Propose a fix"):
            self.assertIn(label, html)

    def test_ui_script_uses_safe_dom_and_no_blocked_routes(self):
        status, raw = request("/ui.js")
        self.assertEqual(status, 200)
        script = raw.decode("utf-8")
        self.assertIn("textContent", script)
        self.assertIn("createElement", script)
        self.assertNotIn("innerHTML", script)
        blocked = (
            "/research/report", "/research/fetch", "/research/multi_report",
            "/documents/index", "/demo/funding", "/agent/run", "/studio/create",
        )
        for route in blocked:
            self.assertNotIn(route, script)

    def test_task_approval_and_execution_lifecycle(self):
        status, created = request("/tasks", {
            "kind": "project_health", "workspace_id": "demo", "inputs": {},
        })
        self.assertEqual(status, 200, created)
        self.assertEqual(created["status"], "awaiting_approval")
        task_id = created["task_id"]
        proposal_id = created["proposal"]["proposal_id"]

        status, tasks = request("/tasks")
        self.assertEqual(status, 200)
        tasks = json.loads(tasks)
        listed = next(item for item in tasks["tasks"] if item["id"] == task_id)
        self.assertEqual(listed["status"], "awaiting_approval")

        status, detail = request(f"/tasks/{task_id}")
        detail = json.loads(detail)
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["task"]["status"], "awaiting_approval")
        self.assertTrue(any(item["id"] == proposal_id for item in detail["proposals"]))

        status, approved = request(f"/proposals/{proposal_id}/approve", {})
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved["status"], "approved")

        status, proposal = request(f"/proposals/{proposal_id}")
        proposal = json.loads(proposal)
        self.assertEqual(status, 200, proposal)
        self.assertEqual(proposal["status"], "approved")

        status, executed = request(f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 200, executed)
        self.assertEqual(executed["status"], "executed")

        status, detail = request(f"/tasks/{task_id}")
        detail = json.loads(detail)
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["task"]["status"], "completed")

    def test_workspaces_endpoint_and_intentional_legacy_boundary(self):
        status, raw = request("/workspaces")
        self.assertEqual(status, 200)
        workspaces = json.loads(raw)
        self.assertEqual(workspaces["workspaces"][0]["id"], "demo")

        status, body = request("/documents/index", {"workspace_id": "demo"})
        self.assertEqual(status, 410, body)


if __name__ == "__main__":
    unittest.main()
