"""Phase 10D.2 tests for canonical task and research source storage."""
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from aegis import api
from aegis.agent_research import ScriptedResearchSelector
from aegis.doc_index import index_db_path
from aegis.multi_research import multi_report, store_path as multi_store_path
from aegis.research import FetchedPage, ResearchError, fetch_and_store, read_source, verify_quote
from aegis.research_store import canonical_source_db_path, research_source_db
from test_chat import request


class TestPhase10D2CanonicalStorage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.appdata = self.base / "appdata"
        self.appdata.mkdir()
        self.tasks_db = self.appdata / "tasks.sqlite3"
        self.workspaces_file = self.base / "workspaces.toml"
        self.workspaces_file.write_text(
            f'[[workspaces]]\nid = "demo"\npath = "{self.workspace.as_posix()}"\n'
            'description = "Demo workspace"\n',
            encoding="utf-8",
        )
        env = patch.dict(
            os.environ,
            {
                "AEGIS_WORKSPACE": str(self.workspace),
                "AEGIS_DATA_DIR": str(self.appdata),
                "AEGIS_TASKS_DB": str(self.tasks_db),
                "AEGIS_WORKSPACES_FILE": str(self.workspaces_file),
            },
        )
        env.start()
        self.addCleanup(env.stop)

    # ---------------- canonical task store ----------------

    def test_agent_research_proposal_lifecycle_uses_canonical_task_store(self):
        text = "Rural school grants close on 30 December each year."
        page = FetchedPage(
            "https://example.org/grants",
            "Grants",
            text,
            hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
        selector = ScriptedResearchSelector({"action": "fetch_user_url", "note": "Check"})

        with patch.object(api, "LlamaResearchSelector", return_value=selector), \
             patch("aegis.research.fetch_public_page", return_value=page) as m_fetch:
            status, created = request(
                "/agent/research",
                {"prompt": "Fetch this page", "url": page.url},
            )
        self.assertEqual(status, 200, created)
        self.assertEqual(created["status"], "awaiting_approval")
        proposal_id = created["proposal"]["id"]
        m_fetch.assert_not_called()
        # No split task DB created inside workspace.
        self.assertFalse((self.workspace / "tasks.sqlite3").exists())
        self.assertTrue(self.tasks_db.is_file())

        status, raw = request(f"/proposals/{proposal_id}")
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["status"], "pending")

        status, approved = request(
            f"/proposals/{proposal_id}/approve",
            {"confirm_destructive": False},
        )
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved["status"], "approved")

        with patch("aegis.research.fetch_public_page", return_value=page):
            status, executed = request(f"/proposals/{proposal_id}/execute", {})
        self.assertEqual(status, 200, executed)
        self.assertEqual(executed["status"], "executed")
        source_id = executed["source"]["source_id"]

        # Stored in canonical research source store and verifiable via API.
        status, verified = request(
            "/research/verify",
            {"source_id": source_id, "quote": "Rural school grants close on 30 December"},
        )
        self.assertEqual(status, 200, verified)
        self.assertTrue(verified["quote_found"])

    # ---------------- canonical research source store ----------------

    def test_single_and_multi_source_share_canonical_store_and_verify_quote(self):
        single_text = "Single source evidence phrase for verification."
        multi_text = "Multi source evidence phrase for verification."
        single_page = FetchedPage(
            "https://example.org/single",
            "Single",
            single_text,
            hashlib.sha256(single_text.encode("utf-8")).hexdigest(),
        )
        multi_page = FetchedPage(
            "https://example.org/multi",
            "Multi",
            multi_text,
            hashlib.sha256(multi_text.encode("utf-8")).hexdigest(),
        )

        with patch("aegis.research.fetch_public_page", return_value=single_page):
            single = fetch_and_store(single_page.url, self.workspace)
        with patch("aegis.multi_research.fetch_public_page", return_value=multi_page):
            multi = multi_report("demo", [multi_page.url])

        self.assertEqual(multi_store_path("demo"), canonical_source_db_path("demo"))
        self.assertEqual(research_source_db(self.workspace), canonical_source_db_path("demo"))
        self.assertFalse((self.workspace / "research_sources.sqlite3").exists())
        self.assertFalse((self.appdata / "workspaces" / "demo" / "research.sqlite3").exists())

        single_id = single["source_id"]
        multi_id = multi["sources"][0]["source_id"]

        self.assertTrue(
            verify_quote(self.workspace, single_id, "Single source evidence phrase")["quote_found"]
        )
        self.assertTrue(
            verify_quote(self.workspace, multi_id, "Multi source evidence phrase")["quote_found"]
        )
        # Also verify via /research/verify route.
        status, body = request(
            "/research/verify",
            {"source_id": multi_id, "quote": "Multi source evidence phrase"},
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(body["quote_found"])

    def test_tamper_detection_on_canonical_source_store(self):
        text = "Untampered canonical source text."
        page = FetchedPage(
            "https://example.org/t",
            "T",
            text,
            hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
        with patch("aegis.research.fetch_public_page", return_value=page):
            source = fetch_and_store(page.url, self.workspace)

        db = research_source_db(self.workspace)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE sources SET text=? WHERE id=?", ("tampered text", source["source_id"]))

        with self.assertRaises(ResearchError):
            verify_quote(self.workspace, source["source_id"], "Untampered canonical source")

    def test_migrates_legacy_workspace_and_multi_dbs_without_overwriting(self):
        old_id = "src_" + "1" * 32
        old_text = "Migrated from legacy workspace research database."
        old_hash = hashlib.sha256(old_text.encode("utf-8")).hexdigest()
        legacy_ws_db = self.workspace / "research_sources.sqlite3"
        with closing(sqlite3.connect(legacy_ws_db)) as conn, conn:
            conn.execute(
                "CREATE TABLE sources (id TEXT PRIMARY KEY, url TEXT, title TEXT, "
                "fetched_at TEXT, sha256 TEXT, text TEXT)"
            )
            conn.execute(
                "INSERT INTO sources VALUES (?,?,?,?,?,?)",
                (old_id, "https://example.org/old", "Old", "2026-01-01T00:00:00+00:00", old_hash, old_text),
            )

        multi_id = "src_" + "2" * 32
        multi_text = "Migrated from legacy multi research database."
        multi_hash = hashlib.sha256(multi_text.encode("utf-8")).hexdigest()
        legacy_multi_dir = self.appdata / "workspaces" / "demo"
        legacy_multi_dir.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(legacy_multi_dir / "research.sqlite3")) as conn, conn:
            conn.execute(
                "CREATE TABLE sources (id TEXT PRIMARY KEY, url TEXT, title TEXT, "
                "fetched_at TEXT, sha256 TEXT, text TEXT)"
            )
            conn.execute(
                "INSERT INTO sources VALUES (?,?,?,?,?,?)",
                (multi_id, "https://example.org/m", "M", "2026-01-02T00:00:00+00:00", multi_hash, multi_text),
            )

        # First read triggers idempotent migration.
        self.assertTrue(
            verify_quote(self.workspace, old_id, "Migrated from legacy workspace")["quote_found"]
        )
        self.assertTrue(
            verify_quote(self.workspace, multi_id, "Migrated from legacy multi")["quote_found"]
        )
        canonical = canonical_source_db_path("demo")
        self.assertTrue(canonical.is_file())

        # Overwrite row in canonical store with newer text and ensure re-migration does NOT overwrite it.
        newer_text = "Newer canonical row text preserved across migration."
        newer_hash = hashlib.sha256(newer_text.encode("utf-8")).hexdigest()
        with closing(sqlite3.connect(canonical)) as conn, conn:
            conn.execute(
                "UPDATE sources SET text=?, sha256=? WHERE id=?",
                (newer_text, newer_hash, old_id),
            )

        url, digest, stored_text = read_source(self.workspace, old_id)
        self.assertEqual(url, "https://example.org/old")
        self.assertEqual(digest, newer_hash)
        self.assertEqual(stored_text, newer_text)

    def test_read_source_missing_does_not_create_empty_db(self):
        with self.assertRaises(ResearchError):
            read_source(self.workspace, "src_" + "a" * 32)
        self.assertFalse(canonical_source_db_path("demo").exists())

    # ---------------- read-only document index routes ----------------

    def test_documents_read_routes_do_not_create_db(self):
        import asyncio

        doc_db = index_db_path("demo", create_dir=False)
        self.assertFalse(doc_db.exists())

        async def asgi_get(path, query):
            scope = {
                "asgi": {"version": "3.0", "spec_version": "2.4"},
                "type": "http",
                "http_version": "1.1",
                "scheme": "http",
                "method": "GET",
                "path": path,
                "query_string": query.encode("utf-8"),
                "client": ("127.0.0.1", 8001),
                "server": ("127.0.0.1", 8000),
                "headers": [(b"host", b"127.0.0.1:8000")],
            }
            events = []

            async def receive():
                return {"type": "http.request", "body": b""}

            async def send(event):
                events.append(event)

            await api.app(scope, receive, send)
            return events[0]["status"], json.loads(b"".join(e.get("body", b"") for e in events))

        st1, body1 = asyncio.run(asgi_get("/documents", "workspace_id=demo"))
        self.assertEqual(st1, 200, body1)
        self.assertEqual(body1["documents"], [])
        self.assertEqual(body1["status"], "missing")

        st2, body2 = asyncio.run(asgi_get("/documents/search", "workspace_id=demo&q=hello"))
        self.assertEqual(st2, 200, body2)
        self.assertEqual(body2["results"], [])
        self.assertEqual(body2["status"]["status"], "missing")

        self.assertFalse(doc_db.exists())
        self.assertFalse(doc_db.parent.exists())

    # ---------------- 10D.1 regression spot-check ----------------

    def test_phase10d1_legacy_blocks_remain_intact(self):
        self.assertEqual(request("/research/report", {"url": "https://example.org/", "question": "Q?"})[0], 410)
        self.assertEqual(request("/documents/index", {"workspace_id": "demo"})[0], 410)


if __name__ == "__main__":
    unittest.main()
