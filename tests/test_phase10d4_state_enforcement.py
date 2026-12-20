"""Phase 10D.4 regression tests for task/step state enforcement and idempotency."""
import tempfile
import threading
import unittest
from pathlib import Path

from aegis.tasks import (
    InvalidStepTransitionError,
    InvalidTransitionError,
    TERMINAL_STEP_STATUSES,
    TERMINAL_TASK_STATUSES,
    TaskEngine,
    TaskEngineError,
    TaskStore,
    TaskStoreError,
    VALID_STEP_TRANSITIONS,
    VALID_TASK_TRANSITIONS,
    is_terminal_step_status,
    validate_step_transition,
    validate_transition,
)
from test_chat import request


class TestPhase10D4StateEnforcement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "tasks.sqlite3"
        self.store = TaskStore(self.db_path)
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)

    def _running_task_with_step(self, step_id="s1", workspace="ws1", risk="write"):
        task = self.engine.create_task("project_health", workspace, {})
        self.engine.start_task(task.id)
        self.engine.add_step(
            task.id, step_id, 0, "tool.op", "1", {"k": "v"}, risk, "project"
        )
        return task

    # ---------------- models ----------------

    def test_models_transition_tables_and_terminal_helpers(self):
        self.assertIn("awaiting_approval", VALID_TASK_TRANSITIONS["running"])
        self.assertNotIn("completed", VALID_TASK_TRANSITIONS["running"])
        self.assertNotIn("partial", VALID_TASK_TRANSITIONS["running"])
        self.assertNotIn("completed", VALID_TASK_TRANSITIONS["paused_unknown"])
        self.assertNotIn("partial", VALID_TASK_TRANSITIONS["paused_unknown"])
        for status in TERMINAL_TASK_STATUSES:
            self.assertEqual(VALID_TASK_TRANSITIONS[status], set())

        self.assertEqual(
            TERMINAL_STEP_STATUSES, {"verified", "unverified", "failed", "skipped"}
        )
        for status in TERMINAL_STEP_STATUSES:
            self.assertTrue(is_terminal_step_status(status))
            self.assertEqual(VALID_STEP_TRANSITIONS[status], set())
        for status in ("pending", "running", "executed", "unknown"):
            self.assertFalse(is_terminal_step_status(status))

        with self.assertRaises(ValueError):
            validate_transition("bogus", "running")
        with self.assertRaises(ValueError):
            validate_transition("draft", "bogus")
        with self.assertRaises(ValueError):
            validate_step_transition("bogus", "running")
        with self.assertRaises(ValueError):
            validate_step_transition("pending", "bogus")

    # ---------------- store boundary ----------------

    def test_store_rejects_invalid_and_unknown_step_statuses(self):
        task = self._running_task_with_step()
        with self.assertRaises(InvalidStepTransitionError):
            self.store.update_step(task.id, "s1", status="not_a_real_status")
        with self.assertRaises(InvalidStepTransitionError):
            self.store.transition_step(task.id, "s1", "not_a_real_status")
        with self.assertRaises(InvalidStepTransitionError):
            self.store.update_step(task.id, "s1", status="verified")
        with self.assertRaises(InvalidStepTransitionError):
            self.store.complete_step(task.id, "s1", "executed")
        self.assertEqual(self.store.get_step(task.id, "s1").status, "pending")

    def test_store_terminal_step_cannot_reopen_and_metadata_update_works(self):
        task = self._running_task_with_step()
        self.store.transition_step(task.id, "s1", "running")
        self.store.transition_step(task.id, "s1", "executed")
        verified = self.store.transition_step(task.id, "s1", "verified")
        self.assertEqual(verified.status, "verified")
        self.assertIsNotNone(verified.finished_at)

        for target in ("pending", "running", "executed", "unknown", "failed", "skipped"):
            with self.subTest(target=target):
                with self.assertRaises(InvalidStepTransitionError):
                    self.store.update_step(task.id, "s1", status=target)
                with self.assertRaises(InvalidStepTransitionError):
                    self.store.transition_step(task.id, "s1", target)

        updated = self.store.update_step(
            task.id,
            "s1",
            result_summary={"note": "metadata-only"},
            verification={"checked": True},
        )
        self.assertEqual(updated.status, "verified")
        self.assertEqual(updated.result_summary, {"note": "metadata-only"})
        self.assertEqual(updated.verification, {"checked": True})
        self.assertTrue(self.store.verify_chain(task.id))

    def test_store_task_transitions_enforced(self):
        task = self.store.create_task("k", "ws1", {})
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "bogus")
        self.store.transition_task(task.id, "running")
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "completed")
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "partial")
        self.store.transition_task(task.id, "verifying")
        completed = self.store.transition_task(task.id, "completed")
        self.assertEqual(completed.status, "completed")
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "running")

    # ---------------- engine boundary ----------------

    def test_engine_complete_step_and_mark_running_rules(self):
        task = self._running_task_with_step()
        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "executed")
        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "verified")

        running = self.engine.mark_step_running(task.id, "s1")
        self.assertEqual(running.status, "running")

        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "verified")
        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "unverified")
        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "skipped")

        executed = self.engine.complete_step(task.id, "s1", "executed")
        self.assertEqual(executed.status, "executed")

        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "verified")

        verified = self.engine.transition_step(task.id, "s1", "verified")
        self.assertEqual(verified.status, "verified")

        with self.assertRaises(TaskEngineError):
            self.engine.mark_step_running(task.id, "s1")

    def test_paused_unknown_cannot_complete_directly_and_multi_step_resolve(self):
        task = self._running_task_with_step("s1")
        self.engine.add_step(
            task.id, "s2", 1, "tool.op", "1", {"k": "v2"}, "write", "project"
        )
        i1 = self.engine.create_step_intent(task.id, "s1", "h1")
        i2 = self.engine.create_step_intent(task.id, "s2", "h2")
        self.engine.mark_step_running(task.id, "s1", intent_id=i1.id)
        self.engine.mark_step_running(task.id, "s2", intent_id=i2.id)

        self.engine.recover({"tool.op": lambda _i: "unknown"})
        self.assertEqual(self.store.get_task(task.id).status, "paused_unknown")
        self.assertEqual(self.store.get_step(task.id, "s1").status, "unknown")
        self.assertEqual(self.store.get_step(task.id, "s2").status, "unknown")

        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "completed")
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "partial")

        with self.assertRaises(TaskEngineError):
            self.engine.resolve_paused_unknown(task.id, "completed")

        still_paused_unknown = self.engine.resolve_paused_unknown(
            task.id, "completed", step_id="s1"
        )
        self.assertEqual(still_paused_unknown.status, "paused_unknown")
        self.assertEqual(self.store.get_step(task.id, "s1").status, "verified")
        self.assertEqual(self.store.get_step(task.id, "s2").status, "unknown")

        resolved = self.engine.resolve_paused_unknown(
            task.id, "not_applied", step_id="s2"
        )
        self.assertEqual(resolved.status, "paused")
        self.assertEqual(self.store.get_step(task.id, "s2").status, "pending")
        self.assertTrue(self.store.verify_chain(task.id))

    # ---------------- recovery retry_safe ----------------

    def test_recover_not_applied_retry_safe_false_blocks_retry(self):
        task = self._running_task_with_step(risk="external")
        intent = self.engine.create_step_intent(
            task.id, "s1", "h1", retry_safe=False
        )
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)
        self.engine.recover({"tool.op": lambda _i: "not_applied"})

        step = self.store.get_step(task.id, "s1")
        recovered_task = self.store.get_task(task.id)
        self.assertEqual(step.status, "unknown")
        self.assertNotEqual(step.status, "pending")
        self.assertEqual(recovered_task.status, "paused_unknown")
        events = self.store.get_events(task.id)
        self.assertIn("retry_blocked", [e.event_type for e in events])
        self.assertTrue(self.store.verify_chain(task.id))

    def test_recover_not_applied_retry_safe_true_resets_to_pending(self):
        task = self._running_task_with_step(risk="write")
        intent = self.engine.create_step_intent(
            task.id, "s1", "h1", retry_safe=True
        )
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)
        self.engine.recover({"tool.op": lambda _i: "not_applied"})

        self.assertEqual(self.store.get_step(task.id, "s1").status, "pending")
        self.assertEqual(self.store.get_task(task.id).status, "paused")
        self.assertTrue(self.store.verify_chain(task.id))

    # ---------------- idempotency & concurrency ----------------

    def test_idempotency_reuse_completed_and_error_cases(self):
        task = self._running_task_with_step()
        first = self.engine.create_step_intent(
            task.id, "s1", "h1", idempotency="supported", idempotency_key="k1"
        )
        reused_open = self.engine.create_step_intent(
            task.id, "s1", "h1", idempotency="supported", idempotency_key="k1"
        )
        self.assertEqual(reused_open.id, first.id)

        with self.assertRaises(TaskEngineError):
            self.engine.create_step_intent(
                task.id, "s1", "h2", idempotency="supported", idempotency_key="k2"
            )

        self.store.reconcile_intent(first.id, "completed")
        reused_completed = self.engine.create_step_intent(
            task.id, "s1", "h1", idempotency="supported", idempotency_key="k1"
        )
        self.assertEqual(reused_completed.id, first.id)

        with self.assertRaises(TaskEngineError):
            self.engine.create_step_intent(
                task.id, "s1", "h3", idempotency="supported", idempotency_key=None
            )
        with self.assertRaises(TaskEngineError):
            self.engine.create_step_intent(
                task.id, "s1", "h4", idempotency="unsupported", idempotency_key="bad"
            )
        with self.assertRaises(ValueError):
            self.store.create_intent(
                task.id, "s1", "h5", idempotency="unsupported", idempotency_key="bad"
            )

        # Non-completed reconciled key cannot silently be reused as completed.
        task2 = self._running_task_with_step(workspace="ws2")
        failed_intent = self.engine.create_step_intent(
            task2.id, "s1", "h6", idempotency="supported", idempotency_key="k-fail"
        )
        self.store.reconcile_intent(failed_intent.id, "not_applied")
        with self.assertRaises(TaskEngineError):
            self.engine.create_step_intent(
                task2.id, "s1", "h6", idempotency="supported", idempotency_key="k-fail"
            )

    def test_concurrent_create_step_intent_allows_only_one_open(self):
        task = self._running_task_with_step()
        other = TaskStore(self.db_path)
        self.addCleanup(other.close)
        engines = [TaskEngine(self.store), TaskEngine(other)]
        barrier = threading.Barrier(2)
        created = []
        errors = []
        lock = threading.Lock()

        def worker(eng, idx):
            try:
                barrier.wait()
                intent = eng.create_step_intent(
                    task.id, "s1", f"h{idx}", idempotency="unsupported"
                )
                with lock:
                    created.append(intent.id)
            except TaskEngineError as exc:
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(engines[0], 0)),
            threading.Thread(target=worker, args=(engines[1], 1)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(created), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.store.count_open_intents(task.id, "s1"), 1)

    # ---------------- 10D.1 regression spot-check ----------------

    def test_phase10d1_legacy_blocks_remain_intact(self):
        for path, payload in (
            ("/research/report", {"url": "https://example.org/", "question": "Q?"}),
            ("/research/fetch", {"url": "https://example.org/"}),
            ("/studio/create", {"title": "T", "body": "B", "format": "pdf"}),
            ("/demo/funding", {}),
            ("/agent/run", {"prompt": "hi"}),
            ("/documents/index", {"workspace_id": "default"}),
            ("/research/multi_report", {"workspace_id": "default", "urls": ["https://example.org/"]}),
        ):
            with self.subTest(path=path):
                status, _body = request(path, payload)
                self.assertEqual(status, 410)


if __name__ == "__main__":
    unittest.main()
