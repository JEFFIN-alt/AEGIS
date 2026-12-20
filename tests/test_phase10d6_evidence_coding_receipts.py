import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis import api
from aegis.coding.analysis import analyze_workspace
from aegis.coding.workflow import start_coding_patch
from aegis.coding.workspace_patch import apply_workspace_patch
from aegis.doc_index import DocumentIndex
from aegis.gateway.base import GatewayUnavailable, ProviderInfo
from aegis.gateway.config import GatewayConfig, ProviderConfig
from aegis.guardian import Policy
from aegis.guardian_v2 import GuardianV2
from aegis.multi_research import multi_report
from aegis.research import FetchedPage
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore
from aegis.workflows.documents_report import start_documents_report


class TestPhase10D6EvidenceCodingReceipts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "workspace"
        self.root.mkdir()
        (self.root / "README.md").write_text(
            "Current evidence phrase is present.\n", encoding="utf-8"
        )
        (self.root / "other.py").write_text("other = True\n", encoding="utf-8")
        self.store = TaskStore(self.base / "tasks.sqlite3")
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)
        self.guardian = GuardianV2(
            self.store, Policy(self.root), workspace_resolver=lambda _id: self.root
        )

    def _index(self):
        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "app")}, clear=False):
            index = DocumentIndex("workspace")
            index.index_workspace(self.root)
        row = index.connection.execute(
            "SELECT id FROM documents WHERE path='README.md'"
        ).fetchone()
        return index, row["id"]

    def test_current_matching_document_evidence_is_verified(self):
        index, document_id = self._index()
        evidence = index.get_document_evidence(
            document_id, "Current evidence phrase", workspace=self.root
        )
        index.close()
        self.assertTrue(evidence["verified"])
        self.assertTrue(evidence["quote_found"])

    def test_changed_or_deleted_document_is_not_verified(self):
        index, document_id = self._index()
        (self.root / "README.md").write_text("Changed source text.\n", encoding="utf-8")
        changed = index.get_document_evidence(
            document_id, "Current evidence phrase", workspace=self.root
        )
        self.assertFalse(changed["verified"])
        self.assertEqual(changed["error"], "Indexed document hash is stale")
        (self.root / "README.md").unlink()
        deleted = index.get_document_evidence(
            document_id, "Current evidence phrase", workspace=self.root
        )
        index.close()
        self.assertFalse(deleted["verified"])
        self.assertIn(deleted["error"], {"FileNotFoundError", "ValueError"})

    def test_tampered_or_nonmatching_excerpt_is_not_verified(self):
        index, document_id = self._index()
        evidence = index.get_document_evidence(
            document_id, "Tampered excerpt", workspace=self.root
        )
        index.close()
        self.assertFalse(evidence["verified"])
        self.assertFalse(evidence["quote_found"])

    def test_all_failed_multi_source_returns_no_report_or_proposal(self):
        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "app")}, clear=False), \
             patch("aegis.multi_research.fetch_public_page", side_effect=RuntimeError("offline")):
            result = multi_report(
                "workspace", ["https://example.org/a", "https://example.org/b"]
            )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["sources"], [])
        self.assertNotIn("proposal", result)
        self.assertNotIn("report_file", result)
        self.assertIn("No supplied URLs", result["error"])

    def test_multi_source_model_summary_uses_public_gateway_and_fallback(self):
        page = FetchedPage(
            "https://example.org/a", "A", "Public evidence",
            hashlib.sha256(b"Public evidence").hexdigest(),
        )

        class Router:
            _owned_store = None

            def __init__(self, decision=None, error=None):
                self.decision = decision
                self.error = error
                self.kwargs = None

            def call(self, request, **kwargs):
                self.kwargs = kwargs
                if self.error:
                    raise self.error
                return self.decision, ProviderInfo("local", "llama_cpp", "stub")

        router = Router({"summary": "Public summary"})
        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "app")}, clear=False), \
             patch("aegis.multi_research.fetch_public_page", return_value=page), \
             patch("aegis.multi_research.get_default_router", return_value=router):
            result = multi_report("workspace", [page.url], model_summary=True)
        self.assertTrue(result["model_used"])
        self.assertEqual(result["providers"], ["local"])
        self.assertIn("Public summary", result["model_summary"])
        self.assertEqual(router.kwargs["data_class"], "public")

        blocked = Router(error=GatewayUnavailable("no consent"))
        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "app2")}, clear=False), \
             patch("aegis.multi_research.fetch_public_page", return_value=page), \
             patch("aegis.multi_research.get_default_router", return_value=blocked):
            fallback = multi_report("workspace", [page.url], model_summary=True)
        self.assertFalse(fallback["model_used"])
        self.assertIn("Model summary unavailable", fallback["model_summary"])

    def test_coding_analysis_path_filter_and_model_honesty(self):
        result = analyze_workspace(self.root, path_filter="README.md")
        self.assertEqual([item["path"] for item in result["files"]], ["README.md"])
        with self.assertRaises(ValueError):
            analyze_workspace(self.root, path_filter="../other.py")
        with self.assertRaises(ValueError):
            analyze_workspace(self.root, path_filter="missing.py")

        workspaces = self.base / "workspaces.toml"
        workspaces.write_text(
            f'[[workspaces]]\nid = "workspace"\npath = "{self.root.as_posix()}"\n',
            encoding="utf-8",
        )
        with patch.dict(os.environ, {
            "AEGIS_DATA_DIR": str(self.base / "api-app"),
            "AEGIS_TASKS_DB": str(self.base / "api-tasks.sqlite3"),
            "AEGIS_WORKSPACES_FILE": str(workspaces),
        }, clear=False):
            response = api.create_task(
                api.TaskCreateRequest(
                    kind="coding_analysis",
                    workspace_id="workspace",
                    inputs={"path": "README.md", "use_model": True},
                )
            )
        self.assertFalse(response["model_used"])
        self.assertIn("unavailable", response["model_summary"])
        self.assertEqual(response["status"], "completed")

    def test_expected_old_sha256_is_bound_and_mismatch_does_not_write(self):
        old = (self.root / "README.md").read_bytes()
        digest = hashlib.sha256(old).hexdigest()
        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "patch-app")}, clear=False):
            result = start_coding_patch(
                self.engine, self.store, self.guardian, "workspace", self.root,
                "README.md", "Updated evidence.\n", "reason", digest,
            )
        self.assertEqual(result["proposal"].args["expected_old_sha256"], digest)
        before = (self.root / "README.md").read_bytes()
        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "patch-app2")}, clear=False), \
             self.assertRaises(ValueError):
            start_coding_patch(
                self.engine, self.store, self.guardian, "workspace", self.root,
                "README.md", "Another update.\n", "reason", "0" * 64,
            )
        self.assertEqual((self.root / "README.md").read_bytes(), before)

    def test_atomic_patch_fsyncs_parent_when_supported(self):
        old = (self.root / "README.md").read_bytes()
        old_hash = hashlib.sha256(old).hexdigest()
        new = "Durable update.\n"
        new_hash = hashlib.sha256(new.encode()).hexdigest()
        with patch("aegis.coding.workspace_patch._fsync_parent") as fsync_parent:
            apply_workspace_patch(self.root, "README.md", old_hash, new, new_hash)
        fsync_parent.assert_called_once()
        called_path = fsync_parent.call_args.args[0]
        self.assertEqual(Path(called_path).resolve(), self.root.resolve())

    def test_receipt_is_derived_from_persisted_model_and_approval_events(self):
        task = self.store.create_task("documents_report", "workspace", {})
        self.store.append_event(task.id, "proposal_approved", {"proposal_id": "p1"})
        self.store.append_event(task.id, "model_call", {
            "provider_id": "local", "model_id": "stub", "outcome": "succeeded",
            "request_hash": "abc",
        })
        receipt = self.store.build_run_receipt(task.id)
        self.assertTrue(receipt["model_used"])
        self.assertEqual(receipt["providers"], ["local"])
        self.assertEqual(receipt["model_calls"][0]["model_id"], "stub")
        self.assertEqual(receipt["approvals"], 1)

    def test_documents_report_success_receipt_records_provider(self):
        provider = ProviderConfig(
            "local", "llama_cpp", "", "stub", ("public", "project"),
            False, 200, None, 10, 512, 2_000_000,
        )
        config = GatewayConfig(False, "auto", (provider,))

        class Router:
            def __init__(self, *args, **kwargs): pass
            def call(self, *args, **kwargs):
                return {"summary": "Evidence summary"}, ProviderInfo("local", "llama_cpp", "stub")

        with patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.base / "app3")}, clear=False), \
             patch("aegis.gateway.config.load_config", return_value=config), \
             patch("aegis.gateway.router.ModelRouter", Router):
            result = start_documents_report(
                self.engine, self.store, self.guardian, "workspace", self.root,
                "evidence", None, True,
            )
        receipt = self.store.build_run_receipt(result["task"].id)
        self.assertTrue(receipt["model_used"])
        self.assertEqual(receipt["providers"], ["local"])


if __name__ == "__main__":
    unittest.main()