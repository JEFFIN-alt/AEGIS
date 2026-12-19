import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

from aegis.guardian import PermissionDenied, Policy
from aegis.guardian_v2 import Decision, GuardianV2
from aegis.registry import RegistryError, ToolRegistry
from aegis.tasks.store import TaskStore, TaskStoreError
from aegis.tool_specs import (
    StrictModel,
    ToolSpec,
    calculate_action_hash,
)


class ReadArgs(StrictModel):
    path: str


class ExternalArgs(StrictModel):
    url: str


class TestGuardianV2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "tasks.sqlite3"
        self.store = TaskStore(self.db)
        self.addCleanup(self.store.close)
        self.guardian = GuardianV2(
            self.store,
            Policy(self.root),
            workspace_resolver=lambda _id: self.root,
        )
        self.task = self.store.create_task("test", "default", {})
        self.store.add_step(
            self.task.id, "s1", 0, "test.tool", "1", {}, "read", "public"
        )

    def read_spec(self, risk="read", data_class="public"):
        return ToolSpec(
            name="test.read",
            version="1",
            args_model=ReadArgs,
            risk=risk,
            data_class=data_class,
            workspace_scope="required",
            retry_safe=True,
            idempotency="unsupported",
            summary=lambda args: f"Read {args.path}",
        )

    def test_typed_args_validation_and_action_hash(self):
        spec = self.read_spec()
        with self.assertRaises(ValueError):
            from aegis.tool_specs import validate_args
            validate_args(spec, {"path": "a.txt", "extra": True})
        hash1 = calculate_action_hash(
            "test.read", "1", {"path": "a.txt"}, "default", "public", "read"
        )
        hash2 = calculate_action_hash(
            "test.read", "1", {"path": "a.txt"}, "default", "public", "read"
        )
        self.assertEqual(hash1, hash2)
        self.assertNotEqual(
            hash1,
            calculate_action_hash(
                "test.read", "1", {"path": "b.txt"}, "default", "public", "read"
            ),
        )

    def test_classification_and_secret_external_denial(self):
        read_spec = self.read_spec()
        self.assertEqual(
            self.guardian.classify(read_spec, {"path": "a.txt"}, "default"),
            Decision.ALLOW,
        )
        write_spec = self.read_spec(risk="write")
        self.assertEqual(
            self.guardian.classify(write_spec, {"path": "a.txt"}, "default"),
            Decision.REQUIRE_PROPOSAL,
        )
        secret_spec = ToolSpec(
            name="test.secret",
            version="1",
            args_model=ExternalArgs,
            risk="external",
            data_class="secret",
            workspace_scope="none",
            retry_safe=False,
            idempotency="unsupported",
            summary="Secret external",
        )
        self.assertEqual(
            self.guardian.classify(secret_spec, {"url": "https://example.org"}, "default"),
            Decision.DENY,
        )

    def test_proposal_approve_consume_replay_and_expiry(self):
        spec = self.read_spec(risk="external")
        proposal = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "a.txt"}
        )
        self.guardian.approve(proposal.id)
        token = self.guardian.consume(
            proposal.id, {"path": "a.txt"}, "default", spec
        )
        self.assertEqual(token.proposal_id, proposal.id)
        with self.assertRaises(TaskStoreError):
            self.store.consume_proposal(
                proposal.id, proposal.action_hash, spec.name, spec.version
            )

    def test_expired_proposal_rejected(self):
        spec = self.read_spec(risk="external")
        expired = (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        ).isoformat()
        proposal = self.guardian.propose(
            self.task.id,
            "s1",
            "default",
            spec,
            {"path": "a.txt"},
            expires_at=expired,
        )
        with self.assertRaises(TaskStoreError):
            self.guardian.approve(proposal.id)

    def test_destructive_requires_confirmation(self):
        spec = ToolSpec(
            name="test.delete",
            version="1",
            args_model=ReadArgs,
            risk="destructive",
            data_class="project",
            workspace_scope="required",
            retry_safe=False,
            idempotency="unsupported",
            summary="Delete",
        )
        proposal = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "a.txt"}
        )
        with self.assertRaises(TaskStoreError):
            self.guardian.approve(proposal.id)
        approved = self.guardian.approve(proposal.id, confirm_destructive=True)
        self.assertIsNotNone(approved.approved_at)

    def test_modified_args_mismatch_and_rejected(self):
        spec = self.read_spec(risk="external")
        proposal = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "a.txt"}
        )
        self.guardian.approve(proposal.id)
        with self.assertRaises(PermissionDenied):
            self.guardian.consume(
                proposal.id, {"path": "b.txt"}, "default", spec
            )
        proposal2 = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "c.txt"}
        )
        self.guardian.reject(proposal2.id)
        with self.assertRaises(TaskStoreError):
            self.guardian.approve(proposal2.id)

    def test_registry_requires_valid_token(self):
        spec = self.read_spec(risk="external")
        proposal = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "a.txt"}
        )
        self.guardian.approve(proposal.id)
        token = self.guardian.consume(
            proposal.id, {"path": "a.txt"}, "default", spec
        )
        registry = ToolRegistry(Policy(self.root))
        registry.register_typed(spec, lambda path: path)
        self.assertEqual(
            registry.execute_authorized(
                spec.name, {"path": "a.txt"}, token, "default"
            ),
            "a.txt",
        )
        with self.assertRaises(RegistryError):
            registry.execute_authorized(
                spec.name, {"path": "b.txt"}, token, "default"
            )
        with self.assertRaises(RegistryError):
            registry.execute_authorized(spec.name, {"path": "a.txt"}, None, "default")

    def test_audit_events_and_chain(self):
        spec = self.read_spec(risk="external")
        proposal = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "a.txt"}
        )
        self.guardian.approve(proposal.id)
        self.guardian.consume(proposal.id, {"path": "a.txt"}, "default", spec)
        types = [event.event_type for event in self.store.get_events(self.task.id)]
        self.assertIn("proposal_created", types)
        self.assertIn("proposal_approved", types)
        self.assertIn("proposal_consumed", types)
        self.assertTrue(self.store.verify_chain(self.task.id))

    def test_concurrent_consume_exactly_one_succeeds(self):
        spec = self.read_spec(risk="external")
        proposal = self.guardian.propose(
            self.task.id, "s1", "default", spec, {"path": "a.txt"}
        )
        self.guardian.approve(proposal.id)
        barrier = threading.Barrier(2)
        results = []

        def consume():
            barrier.wait()
            try:
                self.store.consume_proposal(
                    proposal.id, proposal.action_hash, spec.name, spec.version
                )
                results.append("ok")
            except TaskStoreError:
                results.append("rejected")

        threads = [
            threading.Thread(target=consume),
            threading.Thread(target=consume),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(results.count("rejected"), 1)

    def test_workspace_confinement_and_symlink(self):
        (self.root / "target.txt").write_text("ok", encoding="utf-8")
        resolved = GuardianV2.check_workspace(self.root, "target.txt")
        self.assertEqual(resolved, (self.root / "target.txt").resolve())
        with self.assertRaises(PermissionDenied):
            GuardianV2.check_workspace(self.root, "../outside.txt")
        link = self.root / "link.txt"
        try:
            link.symlink_to(self.root / "target.txt")
        except OSError:
            self.skipTest("Symlinks unavailable")
        with self.assertRaises(PermissionDenied):
            GuardianV2.check_workspace(self.root, "link.txt")


if __name__ == "__main__":
    unittest.main()
