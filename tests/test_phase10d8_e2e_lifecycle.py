"""Phase 10D.8 API-level lifecycle and integration regression coverage."""

import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis import api
from aegis.agent_research import ScriptedResearchSelector
from aegis.doc_index import DocumentIndex
from aegis.research import FetchedPage
from aegis.research_store import canonical_source_db_path
from aegis.tasks.store import InvalidTransitionError, TaskStore


def request(path, data=None, *, peer="127.0.0.1", host="127.0.0.1:8000", **headers):
    """Dispatch one request through the real FastAPI ASGI application."""
    body = json.dumps(data).encode() if data is not None else b""
    values = {"host": host, "content-type": "application/json", **headers}
    scope = {
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "type": "http", "http_version": "1.1", "scheme": "http",
        "method": "POST" if data is not None else "GET", "path": path,
        "query_string": b"", "client": (peer, 8001),
        "server": ("127.0.0.1", 8000),
        "headers": [(k.encode(), v.encode()) for k, v in values.items()],
    }
    events = []

    async def receive():
        return {"type": "http.request", "body": body}

    async def send(event):
        events.append(event)

    asyncio.run(api.app(scope, receive, send))
    raw = b"".join(event.get("body", b"") for event in events)
    return events[0]["status"], json.loads(raw) if raw else None


class TestPhase10D8E2ELifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text(
            "AEGIS evidence document. Trusted execution requires verified evidence.\n",
            encoding="utf-8",
        )
        (self.workspace / "LICENSE").write_text("MIT\n", encoding="utf-8")
        (self.workspace / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
        (self.workspace / "main.py").write_text("print('before')\n", encoding="utf-8")
        (self.workspace / "tests").mkdir()
        (self.workspace / "tests" / "test_smoke.py").write_text(
            "def test_smoke():\n    assert True\n", encoding="utf-8"
        )
        (self.workspace / ".github" / "workflows").mkdir(parents=True)
        (self.workspace / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\n", encoding="utf-8"
        )
        self.appdata = self.base / "appdata"
        self.appdata.mkdir()
        self.tasks_db = self.appdata / "tasks.sqlite3"
        self.workspaces_file = self.base / "workspaces.toml"
        self.workspaces_file.write_text(
            f'[[workspaces]]\nid = "demo"\npath = "{self.workspace.as_posix()}"\n',
            encoding="utf-8",
        )
        self.providers_file = self.base / "providers.toml"
        env = patch.dict(os.environ, {
            "AEGIS_WORKSPACE": str(self.workspace),
            "AEGIS_DATA_DIR": str(self.appdata),
            "AEGIS_TASKS_DB": str(self.tasks_db),
            "AEGIS_WORKSPACES_FILE": str(self.workspaces_file),
            "AEGIS_PROVIDERS_FILE": str(self.providers_file),
        })
        env.start()
        self.addCleanup(env.stop)

    def _snapshot(self, root):
        result = {}
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if path.is_file():
                result[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            else:
                result[rel] = "<dir>"
        return result

    def _snapshot_workspace(self):
        return self._snapshot(self.workspace)

    def _approve_execute(self, proposal_id, execute_path="/execute"):
        status, body = request(f"/proposals/{proposal_id}/approve", {})
        self.assertEqual(status, 200, body)
        status, body = request(f"/proposals/{proposal_id}{execute_path}", {})
        self.assertEqual(status, 200, body)
        return body

    def test_project_health_full_lifecycle_and_receipt(self):
        before = self._snapshot_workspace()
        status, created = request("/tasks", {
            "kind": "project_health", "workspace_id": "demo", "inputs": {},
        })
        self.assertEqual(status, 200, created)
        self.assertEqual(created["status"], "awaiting_approval")
        task_id = created["task_id"]
        proposal_id = created["proposal"]["proposal_id"]
        self.assertFalse((self.appdata / "reports" / "demo" / task_id).exists())

        status, proposal = request(f"/proposals/{proposal_id}")
        self.assertEqual(status, 200, proposal)
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(proposal["risk"], "write")
        self.assertEqual(proposal["data_class"], "project")
        self.assertIn("Project Health", proposal["summary"])

        executed = self._approve_execute(proposal_id)
        self.assertEqual(executed["status"], "executed")
        files = executed["files"]
        self.assertEqual(set(files), {"txt_path", "json_path", "txt_sha256",
                                      "json_sha256", "txt_bytes", "json_bytes"})
        self.assertTrue(Path(files["txt_path"]).is_file())
        self.assertTrue(Path(files["json_path"]).is_file())
        report_dir = self.appdata / "reports" / "demo" / task_id
        self.assertTrue(report_dir.is_dir())
        for path in report_dir.iterdir():
            self.assertTrue(path.is_file())
            self.assertRegex(path.name, r"^health-.*\.(txt|json)$")

        status, details = request(f"/tasks/{task_id}")
        self.assertEqual(status, 200, details)
        self.assertEqual(details["task"]["status"], "completed")
        write_step = next(s for s in details["steps"] if s["step_id"] == "write_report")
        self.assertEqual(write_step["status"], "verified")
        receipt = details["run_receipt"]
        self.assertEqual(receipt["approvals"], 1)
        self.assertFalse(receipt["model_used"])
        self.assertEqual(receipt["providers"], [])
        self.assertEqual(set(receipt["sha256"]), {
            hashlib.sha256((report_dir / p.name).read_bytes()).hexdigest()
            for p in report_dir.iterdir()
        })
        status, _ = request(f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 409)
        self.assertEqual(before, self._snapshot_workspace())

    def test_legacy_routes_are_410_and_extra_fields_are_rejected(self):
        before = self._snapshot_workspace()
        before_appdata = self._snapshot(self.appdata)
        cases = [
            ("/research/report", {"url": "https://example.org/", "question": "Q?"}),
            ("/research/fetch", {"url": "https://example.org/"}),
            ("/research/multi_report", {"workspace_id": "demo", "urls": ["https://example.org/"]}),
            ("/studio/create", {"title": "x", "body": "body", "format": "pdf"}),
            ("/demo/funding", {}),
            ("/agent/run", {"prompt": "x"}),
            ("/documents/index", {"workspace_id": "demo"}),
        ]
        for path, payload in cases:
            status, body = request(path, payload)
            self.assertEqual(status, 410, (path, body))
        status, _ = request("/research/report", {
            "url": "https://example.org/", "question": "Q?", "approved": True,
        })
        self.assertEqual(status, 422)
        self.assertEqual(before, self._snapshot_workspace())
        self.assertEqual(before_appdata, self._snapshot(self.appdata))

    def test_agent_research_canonical_lifecycle_and_quote_verification(self):
        text = "Rural school grants close on 30 December each year."
        page = FetchedPage(
            "https://example.org/grants", "Grants", text,
            hashlib.sha256(text.encode()).hexdigest(),
        )
        selector = ScriptedResearchSelector({"action": "fetch_user_url", "note": "Check"})
        with patch.object(api, "LlamaResearchSelector", return_value=selector), \
             patch("aegis.research.fetch_public_page", return_value=page) as fetch:
            status, created = request("/agent/research", {
                "prompt": "Fetch this page", "url": page.url,
            })
            self.assertEqual(status, 200, created)
            proposal_id = created["proposal"]["id"]
            fetch.assert_not_called()
            executed = self._approve_execute(proposal_id, "/execute_research")
        source_id = executed["source"]["source_id"]
        self.assertTrue(canonical_source_db_path("demo").is_file())
        status, verified = request("/research/verify", {
            "source_id": source_id,
            "quote": "Rural school grants close on 30 December",
        })
        self.assertEqual(status, 200, verified)
        self.assertTrue(verified["quote_found"])

    def test_documents_report_lifecycle_and_stale_evidence(self):
        status, created = request("/tasks", {
            "kind": "documents_report", "workspace_id": "demo",
            "inputs": {"question": "verified evidence"},
        })
        self.assertEqual(status, 200, created)
        task_id = created["task_id"]
        proposal_id = created["proposal"]["proposal_id"]
        executed = self._approve_execute(proposal_id)
        self.assertEqual(executed["status"], "executed")
        report_dir = self.appdata / "reports" / "demo" / task_id
        self.assertTrue(any(report_dir.glob("*.json")))
        manifest = json.loads(next(report_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertTrue(manifest["excerpts"])
        self.assertTrue(all(item["verified"] for item in manifest["excerpts"]))

        index = DocumentIndex("demo")
        try:
            index.index_workspace(self.workspace)
            row = index.connection.execute(
                "SELECT id,path FROM documents WHERE path='README.md'"
            ).fetchone()
            self.assertIsNotNone(row)
            excerpt = "AEGIS evidence document"
            (self.workspace / "README.md").write_text("tampered document\n", encoding="utf-8")
            evidence = index.get_document_evidence(row["id"], excerpt, workspace=self.workspace)
            self.assertFalse(evidence["verified"])
        finally:
            index.close()

    def test_coding_patch_lifecycle_expected_hash_and_replay(self):
        target = self.workspace / "main.py"
        old_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        new_content = "print('after')\n"
        status, created = request("/tasks", {
            "kind": "coding_patch", "workspace_id": "demo",
            "inputs": {"path": "main.py", "new_content": new_content,
                       "expected_old_sha256": old_hash, "reason": "test"},
        })
        self.assertEqual(status, 200, created)
        self.assertEqual(target.read_text(encoding="utf-8"), "print('before')\n")
        proposal_id = created["proposal"]["proposal_id"]
        executed = self._approve_execute(proposal_id)
        self.assertEqual(executed["result"]["new_sha256"], hashlib.sha256(new_content.encode()).hexdigest())
        self.assertEqual(target.read_text(encoding="utf-8"), new_content)
        status, details = request(f"/tasks/{created['task_id']}")
        self.assertEqual(status, 200, details)
        self.assertEqual(details["task"]["status"], "completed")
        status, _ = request(f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 409)

        status, _ = request("/tasks", {
            "kind": "coding_patch", "workspace_id": "demo",
            "inputs": {"path": "main.py", "new_content": "print('bad')\n",
                       "expected_old_sha256": old_hash},
        })
        self.assertEqual(status, 422)
        self.assertEqual(target.read_text(encoding="utf-8"), new_content)

    def test_task_conflict_and_invalid_state_transition(self):
        status, first = request("/tasks", {
            "kind": "project_health", "workspace_id": "demo", "inputs": {},
        })
        self.assertEqual(status, 200, first)
        status, second = request("/tasks", {
            "kind": "project_health", "workspace_id": "demo", "inputs": {},
        })
        self.assertEqual(status, 409, second)

        store = TaskStore(self.tasks_db)
        try:
            task = store.create_task("project_health", "demo", {})
            with self.assertRaises(InvalidTransitionError):
                store.transition_task(task.id, "completed")
        finally:
            store.close()

    def test_provider_and_consent_privacy_spot_check(self):
        self.providers_file.write_text(
            "allow_paid_requests = false\ndefault_mode = \"hosted_only\"\n\n"
            "[[providers]]\nid = \"host\"\nkind = \"openai_compat\"\n"
            "base_url = \"https://example.invalid/v1\"\nmodel = \"x\"\n"
            "api_key_env = \"E2E_SECRET\"\nallowed_data_classes = [\"public\", \"project\"]\n",
            encoding="utf-8",
        )
        os.environ["E2E_SECRET"] = "do-not-return-this"
        status, providers = request("/providers")
        self.assertEqual(status, 200, providers)
        self.assertEqual(providers["providers"][0]["id"], "host")
        self.assertNotIn("api_key_env", providers["providers"][0])
        self.assertNotIn("do-not-return-this", json.dumps(providers))

        consent = {
            "provider_id": "host", "data_class": "project", "granted": True,
            "terms_reviewed_at": "2026-12-20T00:00:00Z", "terms_version": "v1",
        }
        status, body = request("/consents", consent)
        self.assertEqual(status, 200, body)
        status, listed = request("/consents")
        self.assertEqual(status, 200, listed)
        self.assertTrue(any(row["provider_id"] == "host" and row["granted"]
                            for row in listed["consents"]))
        status, _ = request("/consents", {**consent, "granted": False})
        self.assertEqual(status, 200)
        status, _ = request("/consents", {**consent, "data_class": "secret"})
        self.assertEqual(status, 422)


if __name__ == "__main__":
    unittest.main()
