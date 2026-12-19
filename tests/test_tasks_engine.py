import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from aegis.tasks import (
    InvalidTransitionError,
    MAX_STEPS_PER_TASK,
    TaskCapExceededError,
    TaskConflictError,
    TaskEngine,
    TaskNotFoundError,
    TaskStore,
    canonical_json,
    canonical_sha256,
    validate_transition,
)


class TestTaskStoreAndChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "tasks.sqlite3"
        self.store = TaskStore(self.db_path)
        self.addCleanup(self.store.close)

    def test_tables_created(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        names = {r[0] for r in rows}
        expected = {
            "tasks",
            "task_steps",
            "step_intents",
            "proposals",
            "task_events",
            "provider_usage",
            "consents",
        }
        self.assertTrue(expected.issubset(names))

    def test_create_task_and_events_chain(self):
        task = self.store.create_task("project_health", "ws1", {"a": 1})
        self.assertEqual(task.status, "draft")
        events = self.store.get_events(task.id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "created")
        self.assertIsNone(events[0].prev_hash)
        self.assertTrue(self.store.verify_chain(task.id))

    def test_chain_tamper_detected(self):
        task = self.store.create_task("project_health", "ws1", {})
        self.store.transition_task(task.id, "running")
        self.assertTrue(self.store.verify_chain(task.id))

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "UPDATE task_events SET payload_json = ? WHERE id = 1",
                ('{"tampered":true}',),
            )
            conn.commit()

        self.assertFalse(self.store.verify_chain(task.id))

    def test_invalid_transition_rejected(self):
        task = self.store.create_task("project_health", "ws1", {})
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task(task.id, "completed")

    def test_task_not_found(self):
        engine = TaskEngine(self.store)
        with self.assertRaises(TaskNotFoundError):
            engine.start_task("does-not-exist")


class TestTaskEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "tasks.sqlite3"
        self.store = TaskStore(self.db_path)
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)

    def _create_running_task(self, workspace="ws1"):
        task = self.engine.create_task("project_health", workspace, {})
        self.engine.start_task(task.id)
        return task

    def test_start_task_and_workspace_conflict(self):
        t1 = self.engine.create_task("k", "ws1", {})
        self.engine.start_task(t1.id)

        t2 = self.engine.create_task("k", "ws1", {})
        with self.assertRaises(TaskConflictError):
            self.engine.start_task(t2.id)

        t3 = self.engine.create_task("k", "ws2", {})
        started = self.engine.start_task(t3.id)
        self.assertEqual(started.status, "running")

    def test_add_step_and_cap(self):
        task = self._create_running_task()
        for i in range(MAX_STEPS_PER_TASK):
            self.engine.add_step(
                task.id,
                f"s{i}",
                i,
                "fs.read",
                "1",
                {"i": i},
                "read",
                "project",
            )
        with self.assertRaises(TaskCapExceededError):
            self.engine.add_step(
                task.id,
                "overflow",
                MAX_STEPS_PER_TASK,
                "fs.read",
                "1",
                {},
                "read",
                "project",
            )

    def test_cancel_task(self):
        task = self.engine.create_task("k", "ws1", {})
        cancelled = self.engine.cancel_task(task.id)
        self.assertEqual(cancelled.status, "cancelled")
        with self.assertRaises(InvalidTransitionError):
            self.engine.cancel_task(task.id)

        task2 = self._create_running_task("ws2")
        cancelled2 = self.engine.cancel_task(task2.id)
        self.assertEqual(cancelled2.status, "cancelled")

    def test_step_lifecycle_and_completion(self):
        task = self._create_running_task()
        self.engine.add_step(
            task.id, "s1", 0, "fs.read", "1", {"x": 1}, "read", "project"
        )
        running = self.engine.mark_step_running(task.id, "s1")
        self.assertEqual(running.status, "running")
        self.assertIsNotNone(running.started_at)

        done = self.engine.complete_step(
            task.id,
            "s1",
            status="verified",
            result_summary={"ok": True},
            verification={"verified": True},
        )
        self.assertEqual(done.status, "verified")
        self.assertIsNotNone(done.finished_at)
        self.assertTrue(done.verification["verified"])

        types = [e.event_type for e in self.store.get_events(task.id)]
        self.assertIn("step_added", types)
        self.assertIn("step_started", types)
        self.assertIn("step_completed", types)
        self.assertTrue(self.store.verify_chain(task.id))

    def test_intent_recovery_unknown_and_resolve(self):
        task = self._create_running_task()
        self.engine.add_step(
            task.id, "s1", 0, "fs.write", "1", {"x": 1}, "write", "project"
        )
        intent = self.engine.create_step_intent(
            task.id, "s1", "hash123", idempotency="unsupported"
        )
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)

        recovered = self.engine.recover()
        self.assertEqual(len(recovered), 1)
        step = self.store.get_step(task.id, "s1")
        self.assertEqual(step.status, "unknown")
        t = self.store.get_task(task.id)
        self.assertEqual(t.status, "paused_unknown")

        resolved = self.engine.resolve_paused_unknown(task.id, "not_applied")
        self.assertEqual(resolved.status, "paused")
        step = self.store.get_step(task.id, "s1")
        self.assertEqual(step.status, "pending")
        self.assertTrue(self.store.verify_chain(task.id))

    def test_recovery_hook_completed(self):
        task = self._create_running_task()
        self.engine.add_step(
            task.id, "s1", 0, "tool.x", "1", {}, "write", "project"
        )
        intent = self.engine.create_step_intent(task.id, "s1", "h1")
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)

        self.engine.recover(reconcile_hooks={"tool.x": lambda _i: "completed"})
        step = self.store.get_step(task.id, "s1")
        self.assertEqual(step.status, "verified")
        t = self.store.get_task(task.id)
        self.assertEqual(t.status, "paused")

    def test_recovery_hook_not_applied(self):
        task = self._create_running_task()
        self.engine.add_step(
            task.id, "s1", 0, "tool.x", "1", {}, "write", "project"
        )
        intent = self.engine.create_step_intent(task.id, "s1", "h1")
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)

        self.engine.recover(reconcile_hooks={"tool.x": lambda _i: "not_applied"})
        step = self.store.get_step(task.id, "s1")
        self.assertEqual(step.status, "pending")
        t = self.store.get_task(task.id)
        self.assertEqual(t.status, "paused")

    def test_restart_running_without_intent_paused(self):
        task = self._create_running_task()
        self.engine.add_step(
            task.id, "s1", 0, "fs.read", "1", {}, "read", "project"
        )
        self.engine.recover()
        t = self.store.get_task(task.id)
        self.assertEqual(t.status, "paused")

    def test_event_types_and_order(self):
        task = self.engine.create_task("k", "ws1", {})
        self.engine.start_task(task.id)
        self.engine.cancel_task(task.id)
        types = [e.event_type for e in self.store.get_events(task.id)]
        self.assertEqual(types[:3], ["created", "status_changed", "status_changed"])
        self.assertEqual(types[1], "status_changed")


if __name__ == "__main__":
    unittest.main()