"""Phase 10D.3 durable proposal/intent/execution ordering tests."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.coding.workflow import WORKSPACE_APPLY_PATCH_SPEC
from aegis.coding.workspace_patch import apply_workspace_patch
from aegis.guardian import Policy, PermissionDenied
from aegis.guardian_v2 import GuardianV2
from aegis.agent_research import ScriptedResearchSelector, research_once
from aegis.research import FetchedPage, fetch_and_store, read_source
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore
from aegis.tool_specs import StrictModel, ToolSpec
from aegis.workflows.project_health import REPORT_WRITE_SPEC, write_project_health_report


class TestPhase10D3DurableIntents(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.root / "appdata")})
        env.start()
        self.addCleanup(env.stop)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.target = self.workspace / "main.py"
        self.target.write_text("x = 1\n", encoding="utf-8")
        self.store = TaskStore(self.root / "tasks.sqlite3")
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(
            self.store, workspace_resolver=lambda _id: self.workspace
        )
        self.guardian = GuardianV2(
            self.store,
            Policy(self.workspace),
            workspace_resolver=lambda _id: self.workspace,
        )

    def _patch_proposal(self):
        old = self.target.read_bytes()
        new_content = "x = 2\n"
        args = {
            "workspace_id": "ws",
            "task_id": "pending",
            "path": "main.py",
            "expected_old_sha256": hashlib.sha256(old).hexdigest(),
            "new_content": new_content,
            "new_sha256": hashlib.sha256(new_content.encode()).hexdigest(),
            "old_bytes": len(old),
            "new_bytes": len(new_content.encode()),
        }
        task = self.store.create_task("coding_patch", "ws", {})
        args["task_id"] = task.id
        self.store.add_step(
            task.id, "apply_patch", 0, "workspace.apply_patch", "1", {}, "write", "project"
        )
        self.store.transition_task(task.id, "awaiting_approval")
        proposal = self.guardian.propose(
            task.id, "apply_patch", "ws", WORKSPACE_APPLY_PATCH_SPEC, args
        )
        self.guardian.approve(proposal.id)
        return task, proposal

    def test_atomic_begin_persists_intent_before_handler(self):
        task, proposal = self._patch_proposal()
        context = self.guardian.begin_execution(
            proposal.id, proposal.args, "ws", WORKSPACE_APPLY_PATCH_SPEC
        )
        self.assertEqual(self.store.get_task(task.id).status, "running")
        self.assertEqual(self.store.get_step(task.id, "apply_patch").status, "running")
        self.assertEqual(context.intent.proposal_id, proposal.id)
        self.assertIsNotNone(self.store.get_proposal(proposal.id).consumed_at)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "x = 1\n")
        self.assertEqual(
            [event.event_type for event in self.store.get_events(task.id)][-4:],
            ["status_changed", "intent_created", "step_started", "proposal_consumed"],
        )

    def test_crash_before_side_effect_is_not_blindly_retried(self):
        task, proposal = self._patch_proposal()
        self.guardian.begin_execution(
            proposal.id, proposal.args, "ws", WORKSPACE_APPLY_PATCH_SPEC
        )
        self.store.close()
        reopened = TaskStore(self.root / "tasks.sqlite3")
        self.addCleanup(reopened.close)
        recovered = TaskEngine(
            reopened, workspace_resolver=lambda _id: self.workspace
        ).recover()
        self.assertEqual(recovered[0].status, "paused")
        self.assertEqual(reopened.get_step(task.id, "apply_patch").status, "pending")
        self.assertEqual(self.target.read_text(encoding="utf-8"), "x = 1\n")
        self.assertIsNotNone(reopened.get_proposal(proposal.id).consumed_at)
        self.assertIsNone(reopened.get_step(task.id, "apply_patch").started_at)
        self.assertIsNone(reopened.get_step(task.id, "apply_patch").finished_at)

    def test_crash_after_side_effect_reconciles_without_duplicate_write(self):
        task, proposal = self._patch_proposal()
        context = self.guardian.begin_execution(
            proposal.id, proposal.args, "ws", WORKSPACE_APPLY_PATCH_SPEC
        )
        apply_workspace_patch(
            self.workspace,
            proposal.args["path"],
            proposal.args["expected_old_sha256"],
            proposal.args["new_content"],
            proposal.args["new_sha256"],
        )
        self.store.close()
        reopened = TaskStore(self.root / "tasks.sqlite3")
        self.addCleanup(reopened.close)
        engine = TaskEngine(
            reopened, workspace_resolver=lambda _id: self.workspace
        )
        first = engine.recover()
        second = engine.recover()
        self.assertEqual(first[0].status, "completed")
        self.assertEqual(second, [])
        self.assertEqual(reopened.get_step(task.id, "apply_patch").status, "verified")
        self.assertEqual(
            hashlib.sha256(self.target.read_bytes()).hexdigest(),
            proposal.args["new_sha256"],
        )
        self.assertIsNotNone(reopened.get_intent(context.intent.id).reconciled_at)

    def test_replay_and_wrong_hash_are_rejected(self):
        task, proposal = self._patch_proposal()
        with self.assertRaises(PermissionDenied):
            self.guardian.begin_execution(
                proposal.id,
                {**proposal.args, "new_content": "x = 9\n"},
                "ws",
                WORKSPACE_APPLY_PATCH_SPEC,
            )
        context = self.guardian.begin_execution(
            proposal.id, proposal.args, "ws", WORKSPACE_APPLY_PATCH_SPEC
        )
        with self.assertRaises(PermissionDenied):
            self.guardian.begin_execution(
                proposal.id, proposal.args, "ws", WORKSPACE_APPLY_PATCH_SPEC
            )
        self.assertEqual(context.intent.task_id, task.id)

    def test_finalization_rolls_back_as_one_transaction(self):
        task, proposal = self._patch_proposal()
        context = self.guardian.begin_execution(
            proposal.id, proposal.args, "ws", WORKSPACE_APPLY_PATCH_SPEC
        )
        with patch.object(
            self.store,
            "_append_event_in_tx",
            side_effect=RuntimeError("injected finalization failure"),
        ), self.assertRaises(RuntimeError):
            self.store.finalize_authorized_execution(
                task.id, "apply_patch", context.intent.id, "completed"
            )
        self.assertEqual(self.store.get_task(task.id).status, "running")
        self.assertEqual(self.store.get_step(task.id, "apply_patch").status, "running")
        self.assertIsNone(self.store.get_intent(context.intent.id).reconciled_at)

    def test_research_source_id_is_reconcilable_and_idempotent(self):
        page = FetchedPage(
            "https://example.org/page",
            "Page",
            "Durable source evidence.",
            hashlib.sha256(b"Durable source evidence.").hexdigest(),
        )
        with patch("aegis.research.fetch_public_page", return_value=page):
            pending = research_once(
                "Inspect this page",
                page.url,
                ScriptedResearchSelector({"action": "fetch_user_url", "note": "check"}),
                self.workspace,
                guardian=self.guardian,
                workspace_id="ws",
            )
            proposal = self.store.get_proposal(pending["proposal"]["id"])
            self.guardian.approve(proposal.id)

            class FetchArgs(StrictModel):
                url: str
                source_id: str

            spec = ToolSpec(
                name="fetch_user_url", version="1", args_model=FetchArgs,
                risk="external", data_class="public", workspace_scope="none",
                retry_safe=False, idempotency="supported",
                summary=lambda args: f"Fetch {args.url}",
            )
            context = self.guardian.begin_execution(
                proposal.id, proposal.args, "ws", spec
            )
            stored = fetch_and_store(
                proposal.args["url"], self.workspace,
                workspace_id="ws", source_id=proposal.args["source_id"],
            )
        self.assertEqual(stored["source_id"], proposal.args["source_id"])
        self.assertEqual(read_source(self.workspace, stored["source_id"], workspace_id="ws")[0], page.url)
        self.store.close()
        reopened = TaskStore(self.root / "tasks.sqlite3")
        self.addCleanup(reopened.close)
        recovered = TaskEngine(reopened).recover()
        self.assertEqual(recovered[0].status, "completed")
        self.assertEqual(reopened.get_intent(context.intent.id).reconcile_outcome, "completed")

    def test_report_reconcile_requires_both_matching_files(self):
        task = self.store.create_task("project_health", "ws", {})
        self.store.add_step(
            task.id, "write_report", 0, "report.write", "1", {}, "write", "project"
        )
        self.store.transition_task(task.id, "awaiting_approval")
        txt = "report text\n"
        js = '{"ok":true}\n'
        args = {
            "workspace_id": "ws",
            "task_id": task.id,
            "filename_txt": "health-20260101T000000Z.txt",
            "filename_json": "health-20260101T000000Z.json",
            "txt_sha256": hashlib.sha256(txt.encode()).hexdigest(),
            "json_sha256": hashlib.sha256(js.encode()).hexdigest(),
            "txt_bytes": len(txt.encode()),
            "json_bytes": len(js.encode()),
        }
        proposal = self.guardian.propose(
            task.id, "write_report", "ws", REPORT_WRITE_SPEC, args
        )
        self.guardian.approve(proposal.id)
        context = self.guardian.begin_execution(
            proposal.id, args, "ws", REPORT_WRITE_SPEC
        )
        write_project_health_report(txt_content=txt, json_content=js, **args)
        self.store.close()
        reopened = TaskStore(self.root / "tasks.sqlite3")
        self.addCleanup(reopened.close)
        recovered = TaskEngine(reopened).recover()
        self.assertEqual(recovered[0].status, "completed")
        self.assertEqual(reopened.get_intent(context.intent.id).reconcile_outcome, "completed")


if __name__ == "__main__":
    unittest.main()
