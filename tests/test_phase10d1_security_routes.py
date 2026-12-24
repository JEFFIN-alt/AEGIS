"""Phase 10D.1 regression tests for legacy inline side-effect route blocking.

Uses real ASGI dispatch through FastAPI (via tests.test_chat.request) so routing,
LOCAL_ONLY, Pydantic extra="forbid" validation, and HTTP status codes are exercised
without adding optional dependencies such as httpx.
"""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.routing import APIRoute
from reportlab.pdfgen.canvas import Canvas

from aegis import api, gui
from aegis.agent_research import ScriptedResearchSelector
from aegis.brain import BrainError, CHAT_HELP, LlamaServerBackend
from aegis.research import FetchedPage, fetch_and_store
from test_chat import request


def _snapshot(root: Path) -> list[tuple[str, int, str]]:
    if not root.exists():
        return []
    items = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            items.append((path.relative_to(root).as_posix(), path.stat().st_size, digest))
    return items


class TestPhase10D1SecurityRoutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.appdata = self.base / "appdata"
        self.appdata.mkdir()
        self.tasks_db = self.appdata / "tasks.sqlite3"
        env = patch.dict(
            os.environ,
            {
                "AEGIS_WORKSPACE": str(self.workspace),
                "AEGIS_DATA_DIR": str(self.appdata),
                "AEGIS_TASKS_DB": str(self.tasks_db),
            },
        )
        env.start()
        self.addCleanup(env.stop)

        self.blocked_calls = [
            (
                "/research/report",
                {
                    "url": "https://example.org/doc",
                    "question": "What does it say?",
                    "use_model": False,
                },
            ),
            ("/research/fetch", {"url": "https://example.org/doc"}),
            (
                "/studio/create",
                {"title": "Notes", "body": "Hello world", "format": "pdf"},
            ),
            ("/demo/funding", {}),
            ("/agent/run", {"prompt": "Run the offline demo"}),
            ("/documents/index", {"workspace_id": "default"}),
            (
                "/research/multi_report",
                {"workspace_id": "default", "urls": ["https://example.org/a"]},
            ),
        ]

    def test_blocked_legacy_routes_return_410_with_no_side_effects(self):
        ws_before = _snapshot(self.workspace)
        app_before = _snapshot(self.appdata)

        with patch.object(api, "research_report") as m_report, \
             patch.object(api, "fetch_and_store") as m_fetch, \
             patch("aegis.research.fetch_public_page") as m_public, \
             patch("aegis.studio.create_document") as m_studio, \
             patch.object(api, "run_offline_demo") as m_demo, \
             patch.object(api, "run_once") as m_run_once, \
             patch("aegis.doc_index.DocumentIndex.index_workspace") as m_index, \
             patch.object(api, "multi_report") as m_multi, \
             patch.object(LlamaServerBackend, "_request") as m_model:
            for path, payload in self.blocked_calls:
                with self.subTest(path=path):
                    status, body = request(path, payload)
                    self.assertEqual(status, 410, body)
                    self.assertIn("proposal/approval", body["detail"].lower())

            for mock_fn in (
                m_report,
                m_fetch,
                m_public,
                m_studio,
                m_demo,
                m_run_once,
                m_index,
                m_multi,
                m_model,
            ):
                mock_fn.assert_not_called()

        self.assertEqual(_snapshot(self.workspace), ws_before)
        self.assertEqual(_snapshot(self.appdata), app_before)

    def test_gui_act_non_dry_run_blocked_with_410_and_no_side_effects(self):
        ws_before = _snapshot(self.workspace)
        app_before = _snapshot(self.appdata)
        with patch("aegis.gui_exec.focus_window_by_title") as m_focus, \
             patch("aegis.gui_exec.type_text") as m_type, \
             patch("aegis.gui_exec.press_key") as m_key, \
             patch.object(api, "LlamaGuiExecSelector") as m_selector:
            status, body = request(
                "/agent/gui/act",
                {"prompt": "Type hello", "dry_run": False},
            )
        self.assertEqual(status, 410, body)
        self.assertIn("proposal/approval", body["detail"].lower())
        m_focus.assert_not_called()
        m_type.assert_not_called()
        m_key.assert_not_called()
        m_selector.assert_not_called()
        self.assertEqual(_snapshot(self.workspace), ws_before)
        self.assertEqual(_snapshot(self.appdata), app_before)

    def test_no_route_accepts_inline_approved_field(self):
        ws_before = _snapshot(self.workspace)
        app_before = _snapshot(self.appdata)

        cases = [
            ("/research/report", {"url": "https://example.org/", "question": "Q?", "approved": True}, 422),
            ("/research/fetch", {"url": "https://example.org/", "approved": True}, 422),
            ("/studio/create", {"title": "T", "body": "B", "format": "pdf", "approved": True}, 422),
            ("/agent/run", {"prompt": "Run", "approved": True}, 422),
            ("/agent/research", {"prompt": "Fetch", "url": "https://example.org/", "approved": True}, 422),
            ("/agent/gui/act", {"prompt": "Act", "dry_run": False, "approved": True}, 422),
            ("/agent/gui", {"prompt": "Observe", "approved": True}, 422),
            ("/research/verify", {"source_id": "src_" + "a" * 32, "quote": "twelve chars!", "approved": True}, 422),
            ("/documents/index", {"workspace_id": "default", "approved": True}, 422),
            ("/research/multi_report", {"workspace_id": "default", "urls": ["https://example.org/"], "approved": True}, 422),
            ("/tasks", {"kind": "project_health", "workspace_id": "default", "inputs": {}, "approved": True}, 422),
            ("/proposals/prop_123/approve", {"confirm_destructive": False, "approved": True}, 422),
            (
                "/consents",
                {
                    "provider_id": "local",
                    "data_class": "project",
                    "granted": True,
                    "terms_reviewed_at": "2026-12-20T00:00:00Z",
                    "approved": True,
                },
                422,
            ),
            ("/demo/funding", {"approved": True}, 410),
        ]

        with patch.object(api, "research_report") as m_report, \
             patch.object(api, "fetch_and_store") as m_fetch, \
             patch("aegis.research.fetch_public_page") as m_public, \
             patch("aegis.studio.create_document") as m_studio, \
             patch.object(api, "run_offline_demo") as m_demo, \
             patch.object(api, "run_once") as m_run_once, \
             patch("aegis.doc_index.DocumentIndex.index_workspace") as m_index, \
             patch.object(api, "multi_report") as m_multi, \
             patch("aegis.gui_exec.focus_window_by_title") as m_focus, \
             patch("aegis.gui_exec.type_text") as m_type, \
             patch("aegis.gui_exec.press_key") as m_key:
            for path, payload, expected in cases:
                with self.subTest(path=path):
                    status, body = request(path, payload)
                    self.assertEqual(status, expected, body)

            for mock_fn in (
                m_report,
                m_fetch,
                m_public,
                m_studio,
                m_demo,
                m_run_once,
                m_index,
                m_multi,
                m_focus,
                m_type,
                m_key,
            ):
                mock_fn.assert_not_called()

        self.assertEqual(_snapshot(self.workspace), ws_before)
        self.assertEqual(_snapshot(self.appdata), app_before)

    def test_agent_research_only_proposes_and_does_not_fetch(self):
        selector = ScriptedResearchSelector({"action": "fetch_user_url", "note": "Check URL"})
        with patch.object(api, "LlamaResearchSelector", return_value=selector), \
             patch("aegis.research.fetch_public_page") as m_public, \
             patch("aegis.agent_research.fetch_and_store") as m_fetch:
            status, body = request(
                "/agent/research",
                {"prompt": "Check this page", "url": "https://example.org/grants"},
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "awaiting_approval")
        self.assertIsNone(body["source"])
        self.assertIn("proposal", body)
        m_public.assert_not_called()
        m_fetch.assert_not_called()

    def test_read_only_routes_still_work(self):
        pdf = self.workspace / "sample.pdf"
        canvas = Canvas(str(pdf))
        canvas.drawString(40, 700, "Read only check")
        canvas.showPage()
        canvas.save()

        page_text = "Read-only verification excerpt matches stored text."
        page = FetchedPage(
            "https://example.org/ro",
            "RO",
            page_text,
            hashlib.sha256(page_text.encode("utf-8")).hexdigest(),
        )
        with patch("aegis.research.fetch_public_page", return_value=page):
            source = fetch_and_store(page.url, self.workspace)

        mock_obs = gui.GuiObservation(
            False, "linux", "unavailable", None, [], None, False
        )

        for path in ("/health", "/tools", "/workspaces", "/providers", "/consents", "/tasks"):
            with self.subTest(get=path):
                status, raw = request(path)
                self.assertEqual(status, 200, raw)
                self.assertIsInstance(json.loads(raw), dict)

        with patch.object(api, "observe_gui", return_value=mock_obs):
            status, raw = request("/gui/observe")
            self.assertEqual(status, 200, raw)
            self.assertIn("available", json.loads(raw))

        with patch.object(LlamaServerBackend, "model_id", side_effect=BrainError("offline")):
            status, raw = request("/agent/status")
            self.assertEqual(status, 200, raw)
            self.assertFalse(json.loads(raw)["connected"])

        self.assertEqual(request("/")[0], 200)
        self.assertEqual(request("/ui.js")[0], 200)
        self.assertEqual(
            request("/chat", {"prompt": "/help"}),
            (200, {"kind": "capabilities", "message": CHAT_HELP}),
        )

        status, body = request("/studio/read", {"filename": "sample.pdf"})
        self.assertEqual(status, 200, body)
        self.assertIn("Read only check", body["text"])

        status, body = request(
            "/research/verify",
            {"source_id": source["source_id"], "quote": "verification excerpt matches"},
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(body["quote_found"])

    def test_all_routes_classified_and_local_only(self):
        expected_read_only = {
            ("GET", "/openapi.json"),
            ("GET", "/docs"),
            ("GET", "/redoc"),
            ("GET", "/health"),
            ("GET", "/tools"),
            ("GET", "/gui/observe"),
            ("POST", "/agent/gui"),
            ("GET", "/agent/status"),
            ("POST", "/research/verify"),
            ("GET", "/"),
            ("GET", "/ui.js"),
            ("POST", "/chat"),
            ("GET", "/proposals/{proposal_id}"),
            ("GET", "/workspaces"),
            ("GET", "/workspaces/{workspace_id}/overview"),
            ("GET", "/workspaces/{workspace_id}/repo"),
            ("GET", "/workspaces/{workspace_id}/files"),
            ("GET", "/workspaces/{workspace_id}/file"),
            ("POST", "/coding/assist"),
            ("POST", "/coding/plan"),
            ("POST", "/coding/patch/preview"),
            ("GET", "/documents"),
            ("GET", "/documents/search"),
            ("GET", "/providers"),
            ("GET", "/memory"),
            ("GET", "/consents"),
            ("GET", "/tasks"),
            ("GET", "/tasks/{task_id}"),
            ("GET", "/tasks/{task_id}/report"),
            ("POST", "/studio/read"),
            ("POST", "/assistant/search"),
            ("GET", "/assistant/reminders"),
            ("POST", "/assistant/file/explain"),
            ("POST", "/assistant/file/edit/preview"),
            ("GET", "/assistant/integrations/status"),
            ("POST", "/assistant/email/read"),
            ("POST", "/assistant/calendar/read"),
        }
        expected_blocked_legacy = {
            ("POST", "/demo/funding"),
            ("POST", "/agent/run"),
            ("POST", "/research/report"),
            ("POST", "/research/fetch"),
            ("POST", "/documents/index"),
            ("POST", "/research/multi_report"),
            ("POST", "/studio/create"),
        }
        expected_proposal_lifecycle = {
            ("POST", "/agent/gui/act"),
            ("POST", "/agent/research"),
            ("POST", "/proposals/{proposal_id}/approve"),
            ("POST", "/proposals/{proposal_id}/reject"),
            ("POST", "/proposals/{proposal_id}/execute_research"),
            ("POST", "/proposals/{proposal_id}/execute"),
            ("POST", "/consents"),
            ("POST", "/workspaces"),
            ("POST", "/tasks"),
            ("POST", "/tasks/{task_id}/cancel"),
            ("POST", "/memory/remember"),
            ("POST", "/settings/providers"),
            ("POST", "/chat/project-health"),
            ("POST", "/assistant/reminders"),
            ("POST", "/assistant/reminders/{reminder_id}/done"),
            ("POST", "/assistant/file/edit/apply"),
        }

        actual = set()
        for route in api.app.routes:
            if isinstance(route, APIRoute):
                self.assertTrue(
                    any(d.dependency is api._local_only for d in route.dependencies),
                    f"Route {route.path} missing LOCAL_ONLY",
                )
                for method in route.methods:
                    actual.add((method, route.path))

        self.assertEqual(
            actual,
            expected_read_only | expected_blocked_legacy | expected_proposal_lifecycle,
        )


if __name__ == "__main__":
    unittest.main()
