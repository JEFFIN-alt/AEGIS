import os
import tempfile
import unittest
from pathlib import Path

from aegis.appdata import get_app_data_dir
from aegis.coding.workflow import start_coding_patch
from aegis.guardian import Policy
from aegis.guardian_v2 import GuardianV2
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore


class TestCodingPatchCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        os.environ["AEGIS_DATA_DIR"] = str(base / "app")
        self.workspace = base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "main.py").write_text("x = 1\n", encoding="utf-8")
        self.store = TaskStore(base / "tasks.sqlite3")
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)
        self.guardian = GuardianV2(
            self.store, Policy(self.workspace),
            workspace_resolver=lambda _id: self.workspace,
        )

    def test_task_proposal_no_write_and_execute(self):
        before = (self.workspace / "main.py").read_text(encoding="utf-8")
        result = start_coding_patch(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "main.py", "x = 2\n", "change",
        )
        self.assertEqual((self.workspace / "main.py").read_text(encoding="utf-8"), before)
        self.assertEqual(result["task"].status, "awaiting_approval")
        self.store.approve_proposal(result["proposal"].id)

    def test_execute_before_approve_rejected(self):
        result = start_coding_patch(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "main.py", "x = 2\n",
        )
        with self.assertRaises(Exception):
            self.store.consume_proposal(
                result["proposal"].id,
                result["proposal"].action_hash,
                "workspace.apply_patch",
                "1",
            )

    def test_wrong_hash_and_replay(self):
        result = start_coding_patch(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "main.py", "x = 2\n",
        )
        self.store.approve_proposal(result["proposal"].id)
        with self.assertRaises(Exception):
            self.store.consume_proposal(result["proposal"].id, "0" * 64,
                                        "workspace.apply_patch", "1")
        token = self.store.consume_proposal(
            result["proposal"].id, result["proposal"].action_hash,
            "workspace.apply_patch", "1",
        )
        self.assertEqual(token.tool_name, "workspace.apply_patch")
        with self.assertRaises(Exception):
            self.store.consume_proposal(
                result["proposal"].id, result["proposal"].action_hash,
                "workspace.apply_patch", "1",
            )

    def test_deny_traversal_and_old_hash(self):
        from aegis.coding.patches import build_patch
        with self.assertRaises(ValueError):
            build_patch(self.workspace, "../x", "x")
        with self.assertRaises(ValueError):
            build_patch(self.workspace, ".env", "x")
        from aegis.coding.workspace_patch import apply_workspace_patch
        with self.assertRaises(ValueError):
            apply_workspace_patch(self.workspace, "main.py", "0" * 64, "x = 2\n",
                                  "0" * 64)

    def test_restart_store_and_staging(self):
        result = start_coding_patch(
            self.engine, self.store, self.guardian, "test",
            self.workspace, "main.py", "x = 2\n",
        )
        proposal_id = result["proposal"].id
        self.store.close()
        reopened = TaskStore(self.store.db_path)
        self.addCleanup(reopened.close)
        proposal = reopened.get_proposal(proposal_id)
        reopened.approve_proposal(proposal_id)
        staging = get_app_data_dir() / "staging" / "test" / result["task"].id
        self.assertTrue((staging / "patch.json").is_file())
        self.assertTrue(reopened.get_proposal(proposal_id).approved_at)


if __name__ == "__main__":
    unittest.main()
