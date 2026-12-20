import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from aegis.tasks import (
    InvalidTransitionError,
    MAX_STEPS_PER_TASK,
    TaskCapExceededError,
    TaskConflictError,
    TaskEngine,
    TaskEngineError,
    TaskNotFoundError,
    TaskStore,
    TaskStoreError,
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

        executed = self.engine.complete_step(
            task.id,
            "s1",
            status="executed",
            result_summary={"ok": True},
            verification={"verified": True},
        )
        self.assertEqual(executed.status, "executed")
        done = self.engine.transition_step(
            task.id,
            "s1",
            "verified",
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
        self.assertEqual(t.status, "completed")

    def test_recovery_hook_not_applied(self):
        task = self._create_running_task()
        self.engine.add_step(
            task.id, "s1", 0, "tool.x", "1", {}, "write", "project"
        )
        intent = self.engine.create_step_intent(
            task.id, "s1", "h1", retry_safe=True
        )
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


class TestTaskEngineHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "tasks.sqlite3"
        self.store = TaskStore(self.db_path)
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)

    def test_invalid_step_transition_rejected(self):
        task = self.engine.create_task("k", "ws1", {})
        self.engine.start_task(task.id)
        self.engine.add_step(task.id, "s1", 0, "fs.read", "1", {}, "read", "project")
        with self.assertRaises(TaskEngineError):
            self.engine.complete_step(task.id, "s1", "verified")

    def test_atomic_rollback_when_event_insert_fails(self):
        task = self.store.create_task("k", "ws1", {})
        original = self.store._append_event_in_tx

        def fail(*args, **kwargs):
            raise sqlite3.DatabaseError("event failure")

        with mock.patch.object(self.store, "_append_event_in_tx", side_effect=fail):
            with self.assertRaises(sqlite3.DatabaseError):
                self.store.transition_task(task.id, "running")
        self.assertEqual(self.store.get_task(task.id).status, "draft")

    def test_close_reopen_real_database(self):
        task = self.engine.create_task("k", "ws1", {})
        self.engine.start_task(task.id)
        self.store.close()
        reopened = TaskStore(self.db_path)
        self.addCleanup(reopened.close)
        stored = reopened.get_task(task.id)
        self.assertEqual(stored.status, "running")
        self.assertTrue(reopened.verify_chain(task.id))

    def test_crash_open_intent_close_reopen_per_step_resolve(self):
        task = self.engine.create_task("k", "ws1", {})
        self.engine.start_task(task.id)
        self.engine.add_step(task.id, "s1", 0, "tool.x", "1", {}, "write", "project")
        intent = self.engine.create_step_intent(task.id, "s1", "h1")
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)
        self.store.close()

        reopened = TaskStore(self.db_path)
        self.addCleanup(reopened.close)
        engine = TaskEngine(reopened)
        engine.recover({"tool.x": lambda _i: "unknown"})
        stored = reopened.get_task(task.id)
        self.assertEqual(stored.status, "paused_unknown")
        resolved = engine.resolve_paused_unknown(task.id, "not_applied", "s1")
        self.assertEqual(resolved.status, "paused")

    def test_retry_safe_false_blocks_automatic_retry(self):
        task = self.engine.create_task("k", "ws1", {})
        self.engine.start_task(task.id)
        self.engine.add_step(task.id, "s1", 0, "tool.x", "1", {}, "external", "project")
        intent = self.engine.create_step_intent(
            task.id, "s1", "h1", retry_safe=False
        )
        self.engine.mark_step_running(task.id, "s1", intent_id=intent.id)
        self.engine.recover({"tool.x": lambda _i: "not_applied"})
        self.assertEqual(self.store.get_step(task.id, "s1").status, "unknown")
        self.assertEqual(self.store.get_task(task.id).status, "paused_unknown")
        types = [event.event_type for event in self.store.get_events(task.id)]
        self.assertIn("retry_blocked", types)

    def test_duplicate_open_intent_rejected_and_idempotency_reuse(self):
        task = self.engine.create_task("k", "ws1", {})
        self.engine.add_step(task.id, "s1", 0, "tool.x", "1", {}, "read", "project")
        first = self.engine.create_step_intent(
            task.id,
            "s1",
            "h1",
            idempotency_key="key-1",
            idempotency="supported",
        )
        with self.assertRaises(TaskEngineError):
            self.engine.create_step_intent(
                task.id,
                "s1",
                "h2",
                idempotency_key="key-2",
                idempotency="supported",
            )
        reused = self.engine.create_step_intent(
            task.id,
            "s1",
            "h1",
            idempotency_key="key-1",
            idempotency="supported",
        )
        self.assertEqual(reused.id, first.id)
        with self.assertRaises(TaskEngineError):
            self.engine.create_step_intent(
                task.id,
                "s1",
                "h3",
                idempotency_key="unsupported-key",
                idempotency="unsupported",
            )

    def test_cancel_write_intent_defers_readonly_immediate(self):
        write_task = self.engine.create_task("k", "ws-write", {})
        self.engine.start_task(write_task.id)
        self.engine.add_step(
            write_task.id, "s1", 0, "tool.write", "1", {}, "write", "project"
        )
        intent = self.engine.create_step_intent(write_task.id, "s1", "h1")
        self.engine.mark_step_running(write_task.id, "s1", intent_id=intent.id)
        deferred = self.engine.cancel_task(write_task.id)
        self.assertIsNotNone(deferred.cancel_requested_at)
        self.assertEqual(deferred.status, "running")

        read_task = self.engine.create_task("k", "ws-read", {})
        self.engine.start_task(read_task.id)
        self.engine.add_step(
            read_task.id, "s1", 0, "fs.read", "1", {}, "read", "project"
        )
        cancelled = self.engine.cancel_task(read_task.id)
        self.assertEqual(cancelled.status, "cancelled")

    def test_two_store_instances_concurrent_writes(self):
        other = TaskStore(self.db_path)
        self.addCleanup(other.close)
        barrier = threading.Barrier(2)
        errors = []

        def create(store, kind):
            try:
                barrier.wait()
                store.create_task(kind, "ws-" + kind, {})
            except BaseException as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=create, args=(self.store, "a")),
            threading.Thread(target=create, args=(other, "b")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.store.list_tasks()), 2)
        for task in self.store.list_tasks():
            self.assertTrue(self.store.verify_chain(task.id))

    def test_migration_user_version_indexes_and_cancel_column(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
            }
            indexes = {
                row[1]
                for row in connection.execute("PRAGMA index_list(task_events)").fetchall()
            }
        self.assertEqual(version, 3)
        self.assertIn("cancel_requested_at", columns)
        self.assertIn("idx_task_events_task_id_id", indexes)

    def test_json_size_bounds_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create_task("k", "ws1", {"data": "x" * 70_000})
        task = self.store.create_task("k", "ws1", {})
        with self.assertRaises(ValueError):
            self.store.add_step(
                task.id,
                "s1",
                0,
                "tool.x",
                "1",
                {"data": "x" * 70_000},
                "read",
                "project",
            )

if __name__ == "__main__":
    unittest.main()
