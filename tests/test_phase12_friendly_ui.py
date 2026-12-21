"""Phase 12A human-friendly UI, POST /workspaces, and approve->execute chain tests."""

import asyncio
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.api import app
from test_chat import request


def _asgi_request(
    method: str,
    path: str,
    data: dict | None = None,
    *,
    peer: str = "127.0.0.1",
    host: str = "127.0.0.1:8000",
) -> tuple[int, dict | bytes]:
    body = json.dumps(data).encode("utf-8") if data is not None else b""
    headers = [(b"host", host.encode("utf-8")), (b"accept", b"application/json")]
    if data is not None:
        headers.append((b"content-type", b"application/json"))
    scope = {
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "type": "http",
        "http_version": "1.1",
        "scheme": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "client": (peer, 8001),
        "server": ("127.0.0.1", 8000),
        "headers": headers,
    }
    events = []

    async def receive():
        return {"type": "http.request", "body": body}

    async def send(ev):
        events.append(ev)

    asyncio.run(app(scope, receive, send))
    raw = b"".join(e.get("body", b"") for e in events)
    try:
        return events[0]["status"], json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return events[0]["status"], raw


class TestPhase12FriendlyUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.workspace / "LICENSE").write_text("MIT License\n", encoding="utf-8")
        self.extra_dir = self.base / "second_project"
        self.extra_dir.mkdir()
        self.appdata = self.base / "appdata"
        self.appdata.mkdir()
        self.workspaces_file = self.base / "workspaces.toml"
        self.workspaces_file.write_text(
            f'[[workspaces]]\nid = "demo"\npath = "{self.workspace.as_posix()}"\n'
            'description = "Initial demo project"\n',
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

    def test_index_html_serves_phase12a_skill_cards_and_modals(self):
        status, raw = request("/")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        for label in (
            "Check my project",
            "Explain a file",
            "Propose a fix",
            "Find in documents",
            "Research a webpage",
            "Watch a GitHub repo",
            "Coming soon",
            "Recent work",
            "Advanced",
            "Tasks &amp; Approvals",
            "Legacy Studio",
            "Add project",
            'id="approvalModalBackdrop"',
            'id="addProjectModalBackdrop"',
            'id="view-skill-health"',
            'id="view-health-result"',
            'id="view-settings"',
            'role="log"',
        ):
            self.assertIn(label, html)
        # No external web fonts or CDN origins.
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("cdn.jsdelivr.net", html)
        self.assertNotIn("unpkg.com", html)
        # No inline create route exposure.
        self.assertNotIn("/studio/create", html)

    def test_ui_js_safe_dom_and_no_blocked_legacy_routes(self):
        status, raw = request("/ui.js")
        self.assertEqual(status, 200)
        js = raw.decode("utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertIn("textContent", js)
        self.assertIn("createElement", js)
        self.assertIn("createTextNode", js)
        for blocked in (
            "studio/create",
            "research/report",
            "research/fetch",
            "research/multi_report",
            "documents/index",
            "demo/funding",
            "agent/run",
        ):
            self.assertNotIn(blocked, js)

    def test_post_workspaces_happy_path_preserves_existing(self):
        status, body = _asgi_request("POST", "/workspaces", {
            "id": "second-proj",
            "path": str(self.extra_dir),
            "description": "Added via Phase 12A",
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {
            "id": "second-proj",
            "description": "Added via Phase 12A",
            "created": True,
        })
        status, listed = _asgi_request("GET", "/workspaces")
        self.assertEqual(status, 200, listed)
        ids = [item["id"] for item in listed["workspaces"]]
        self.assertEqual(ids, ["demo", "second-proj"])
        parsed = tomllib.loads(self.workspaces_file.read_text(encoding="utf-8"))
        self.assertEqual(parsed["workspaces"][0]["id"], "demo")
        self.assertEqual(parsed["workspaces"][0]["description"], "Initial demo project")
        self.assertEqual(parsed["workspaces"][1]["id"], "second-proj")

    def test_post_workspaces_validation_and_local_only(self):
        # Bad id
        status, _ = _asgi_request("POST", "/workspaces", {
            "id": "bad id!", "path": str(self.extra_dir),
        })
        self.assertEqual(status, 422)

        # Reserved id
        status, _ = _asgi_request("POST", "/workspaces", {
            "id": "default", "path": str(self.extra_dir),
        })
        self.assertEqual(status, 422)

        # Relative path
        status, _ = _asgi_request("POST", "/workspaces", {
            "id": "rel-proj", "path": "relative/folder",
        })
        self.assertEqual(status, 422)

        # Missing path
        status, _ = _asgi_request("POST", "/workspaces", {
            "id": "missing-proj", "path": str(self.base / "does_not_exist"),
        })
        self.assertEqual(status, 422)

        # Symlink / reparse path rejected
        with patch("aegis.workspaces._is_link_or_reparse", return_value=True):
            status, _ = _asgi_request("POST", "/workspaces", {
                "id": "sym-proj", "path": str(self.extra_dir),
            })
            self.assertEqual(status, 422)

        # Duplicate id -> 409
        status, dup = _asgi_request("POST", "/workspaces", {
            "id": "demo", "path": str(self.extra_dir),
        })
        self.assertEqual(status, 409, dup)

        # Extra field rejected -> 422 (extra="forbid")
        status, _ = _asgi_request("POST", "/workspaces", {
            "id": "extra-proj", "path": str(self.extra_dir), "approved": True,
        })
        self.assertEqual(status, 422)

        # Non-loopback peer rejected -> 403 (LOCAL_ONLY)
        status, _ = _asgi_request(
            "POST", "/workspaces",
            {"id": "remote-proj", "path": str(self.extra_dir)},
            peer="192.0.2.55",
        )
        self.assertEqual(status, 403)

    def test_project_health_chain_requires_separate_approve_then_execute(self):
        status, created = _asgi_request("POST", "/tasks", {
            "kind": "project_health",
            "workspace_id": "demo",
            "inputs": {"model_summary": False},
        })
        self.assertEqual(status, 200, created)
        task_id = created["task_id"]
        proposal_id = created["proposal"]["proposal_id"]

        # Calling execute without prior approve MUST fail closed (409).
        status, premature = _asgi_request("POST", f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 409, premature)

        # Separate approve -> execute chain succeeds.
        status, approved = _asgi_request("POST", f"/proposals/{proposal_id}/approve", {
            "confirm_destructive": False,
        })
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved["status"], "approved")

        status, executed = _asgi_request("POST", f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 200, executed)
        self.assertEqual(executed["status"], "executed")

        status, detail = _asgi_request("GET", f"/tasks/{task_id}")
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["task"]["status"], "completed")
        write_step = next(s for s in detail["steps"] if s["step_id"] == "write_report")
        self.assertEqual(write_step["status"], "verified")
        self.assertEqual(detail["run_receipt"]["approvals"], 1)

    def test_chat_help_still_works(self):
        status, body = _asgi_request("POST", "/chat", {"prompt": "/help"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["kind"], "capabilities")


if __name__ == "__main__":
    unittest.main()
