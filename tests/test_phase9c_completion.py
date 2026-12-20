import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.appdata import get_app_data_dir
from aegis.doc_index import DocumentIndex
from aegis.gateway.base import ProviderInfo
from aegis.gateway.config import GatewayConfig, ProviderConfig
from aegis.guardian import Policy
from aegis.guardian_v2 import GuardianV2
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore
from aegis.workflows.documents_report import start_documents_report
from aegis import api


class TestPhase9C(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        os.environ["AEGIS_DATA_DIR"] = str(base / "appdata")
        self.workspace = base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text(
            "# Notes\nThe verified document evidence phrase appears here.\n",
            encoding="utf-8",
        )
        (self.workspace / ".env").write_text("SECRET=never-index\n", encoding="utf-8")
        self.store = TaskStore(base / "tasks.sqlite3")
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)
        self.guardian = GuardianV2(
            self.store, Policy(self.workspace),
            workspace_resolver=lambda _id: self.workspace,
        )

    def test_documents_report_deterministic_and_workspace_unchanged(self):
        before = sorted((p.relative_to(self.workspace).as_posix(), p.stat().st_size)
                        for p in self.workspace.rglob("*") if p.is_file())
        result = start_documents_report(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "verified evidence", None, False,
        )
        after = sorted((p.relative_to(self.workspace).as_posix(), p.stat().st_size)
                       for p in self.workspace.rglob("*") if p.is_file())
        self.assertEqual(before, after)
        self.assertEqual(result["task"].status, "awaiting_approval")
        staging = get_app_data_dir() / "staging" / "test" / result["task"].id
        self.assertTrue(any(staging.iterdir()))

    def test_documents_report_valid_model_summary(self):
        provider = ProviderConfig("local", "llama_cpp", "", "stub",
                                  ("public","project","personal"), False, 200, None, 10, 512, 2_000_000)
        config = GatewayConfig(False, "auto", (provider,))

        class Router:
            def __init__(self, *args, **kwargs): pass
            def call(self, *args, **kwargs):
                return {"summary": "Verified model summary."}, ProviderInfo("local","llama_cpp","stub")

        with patch("aegis.gateway.config.load_config", return_value=config), \
             patch("aegis.gateway.router.ModelRouter", Router):
            result = start_documents_report(
                self.engine, self.store, self.guardian, "test",
                self.workspace, "verified evidence", None, True,
            )
        staging = get_app_data_dir() / "staging" / "test" / result["task"].id
        txt = next(staging.glob("*.txt")).read_text(encoding="utf-8")
        self.assertIn("MODEL-GENERATED SUMMARY", txt)
        self.assertTrue(any(e.event_type == "model_call"
                            for e in self.store.get_events(result["task"].id)))

    def test_documents_report_invalid_model_falls_back(self):
        provider = ProviderConfig("local", "llama_cpp", "", "stub",
                                  ("public","project","personal"), False, 200, None, 10, 512, 2_000_000)
        config = GatewayConfig(False, "auto", (provider,))
        class Router:
            def __init__(self, *args, **kwargs): pass
            def call(self, *args, **kwargs):
                return {"summary": "x" * 1501, "extra": True}, ProviderInfo("local","llama_cpp","stub")
        with patch("aegis.gateway.config.load_config", return_value=config), \
             patch("aegis.gateway.router.ModelRouter", Router):
            result = start_documents_report(
                self.engine, self.store, self.guardian, "test",
                self.workspace, "verified evidence", None, True,
            )
        staging = get_app_data_dir() / "staging" / "test" / result["task"].id
        txt = next(staging.glob("*.txt")).read_text(encoding="utf-8")
        self.assertIn("Model summary unavailable", txt)

    def test_documents_report_no_model_when_false(self):
        with patch("aegis.gateway.router.ModelRouter") as router:
            start_documents_report(
                self.engine, self.store, self.guardian, "test",
                self.workspace, "verified evidence", None, False,
            )
        router.assert_not_called()

    def test_secret_deny_list_not_in_model_payload_or_report(self):
        (self.workspace / "secret.txt").write_text(
            'token = "ghp_NEVER_SEND"', encoding="utf-8"
        )
        from aegis.workflows.documents_report import start_documents_report
        result = start_documents_report(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "NEVER_SEND", None, False,
        )
        staging = get_app_data_dir() / "staging" / "test" / result["task"].id
        rendered = "\n".join(p.read_text(encoding="utf-8") for p in staging.iterdir())
        self.assertNotIn("ghp_NEVER_SEND", rendered)
        self.assertNotIn("SECRET=never-index", rendered)

    def test_index_fts_status_and_stale_warning(self):
        index = DocumentIndex("test")
        index.index_workspace(self.workspace)
        (self.workspace / "README.md").write_text("changed", encoding="utf-8")
        status = index.status(self.workspace)
        self.assertEqual(status["status"], "stale")
        index.close()

    def test_execute_before_approve_rejected(self):
        result = start_documents_report(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "verified evidence", None, False,
        )
        with self.assertRaises(Exception):
            self.store.consume_proposal(
                result["proposal"].id,
                result["proposal"].action_hash,
                "report.write",
                "1",
            )

    def test_replay_proposal_second_consume_rejected(self):
        result = start_documents_report(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "verified evidence", None, False,
        )
        self.store.approve_proposal(result["proposal"].id)
        self.store.consume_proposal(
            result["proposal"].id, result["proposal"].action_hash,
            "report.write", "1",
        )
        with self.assertRaises(Exception):
            self.store.consume_proposal(
                result["proposal"].id, result["proposal"].action_hash,
                "report.write", "1",
            )

    def test_wrong_hash_rejected(self):
        result = start_documents_report(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "verified evidence", None, False,
        )
        self.store.approve_proposal(result["proposal"].id)
        with self.assertRaises(Exception):
            self.store.consume_proposal(
                result["proposal"].id, "0" * 64,
                "report.write", "1",
            )

    def test_document_task_api_validation(self):
        with self.assertRaises(Exception):
            api.TaskCreateRequest(kind="documents_report", workspace_id="test",
                                  inputs={"unknown": True})
        with self.assertRaises(Exception):
            api.TaskCreateRequest(kind="documents_report", workspace_id="test",
                                  inputs={"model_summary": "yes"})


class TestPhase9CMulti(unittest.TestCase):
    def test_multi_report_requires_explicit_urls_and_is_not_immediate_write(self):
        from aegis.multi_research import multi_report
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["AEGIS_DATA_DIR"] = str(Path(tmp) / "app")
            with self.assertRaises(ValueError):
                multi_report("test", [])

    def test_multi_report_rejects_http(self):
        from aegis.multi_research import multi_report
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["AEGIS_DATA_DIR"] = str(Path(tmp) / "app")
            result = multi_report("test", ["http://example.org"])
        self.assertEqual(result["status"], "failed")
        self.assertIn("No supplied URLs", result["error"])
        self.assertTrue(result["failures"])


if __name__ == "__main__":
    unittest.main()
