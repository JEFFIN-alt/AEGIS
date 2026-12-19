import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.routing import APIRoute
from pydantic import ValidationError
from fastapi import HTTPException

from aegis import api
from aegis.gateway.base import ProviderInfo
from aegis.gateway.config import GatewayConfig, ProviderConfig
from aegis.gateway.router import ModelRouter
from aegis.guardian import Policy
from aegis.guardian_v2 import GuardianV2
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore
from aegis.workflows.project_health import start_project_health


class StubProvider:
    id = "stub"
    kind = "llama_cpp"
    model = "stub-model"
    allowed_data_classes = ("public", "project", "personal")
    paid = False
    daily_request_limit = 200
    timeout_s = 10
    max_tokens = 100
    def available(self): return True
    def decide(self, request, **kwargs): return {"summary": "stub summary"}


class TestPhase7bConsent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = TaskStore(self.root / "tasks.sqlite3")
        self.addCleanup(self.store.close)

    def test_consent_request_missing_timestamp_extra_and_secret(self):
        with self.assertRaises(ValidationError):
            api.ConsentRequest(provider_id="p", data_class="project", granted=True,
                               terms_reviewed_at="", terms_version=None)
        with self.assertRaises(ValidationError):
            api.ConsentRequest(provider_id="p", data_class="project", granted=True,
                               terms_reviewed_at="2026-01-01T00:00:00Z", extra=True)
        with self.assertRaises(ValidationError):
            api.ConsentRequest(provider_id="p", data_class="secret", granted=True,
                               terms_reviewed_at="2026-01-01T00:00:00Z")

    def test_store_latest_consent_grant_revoke(self):
        self.store.record_consent("host", "project", True, "2026-01-01T00:00:00Z")
        self.assertTrue(self.store.get_consent("host", "project"))
        self.store.record_consent("host", "project", False, "2026-01-02T00:00:00Z")
        self.assertFalse(self.store.get_consent("host", "project"))

    def test_secret_store_consent_rejected(self):
        with self.assertRaises(ValueError):
            self.store.record_consent("host", "secret", True, "2026-01-01T00:00:00Z")

    def test_router_project_without_consent_and_with_consent(self):
        hosted = type("Hosted", (), {})()
        hosted.id = "host"
        hosted.kind = "openai_compat"
        hosted.model = "host-model"
        hosted.allowed_data_classes = ("project",)
        hosted.paid = False
        hosted.daily_request_limit = 50
        hosted.timeout_s = 10
        hosted.max_tokens = 100
        hosted.available = lambda: True
        router = ModelRouter(GatewayConfig(False, "hosted_only", ()), self.store,
                             mode="hosted_only", providers=[hosted])
        with self.assertRaises(Exception):
            router.select_provider("project", "hosted_only")
        self.store.record_consent("host", "project", True, "2026-01-01T00:00:00Z")
        self.assertEqual(router.select_provider("project", "hosted_only").id, "host")
        self.store.record_consent("host", "project", False, "2026-01-02T00:00:00Z")
        with self.assertRaises(Exception):
            router.select_provider("project", "hosted_only")

    def test_public_does_not_require_consent_paid_default_block(self):
        hosted = type("Hosted", (), {})()
        hosted.id = "public-host"
        hosted.kind = "openai_compat"
        hosted.model = "host-model"
        hosted.allowed_data_classes = ("public",)
        hosted.paid = False
        hosted.daily_request_limit = 50
        hosted.timeout_s = 10
        hosted.max_tokens = 100
        hosted.available = lambda: True
        router = ModelRouter(GatewayConfig(False, "hosted_only", ()), self.store,
                             providers=[hosted])
        self.assertEqual(router.select_provider("public", "hosted_only").id, "public-host")
        paid = hosted
        paid.id = "paid"
        paid.paid = True
        paid_router = ModelRouter(GatewayConfig(False, "hosted_only", ()), self.store,
                                  providers=[paid])
        with self.assertRaises(Exception):
            paid_router.select_provider("public", "hosted_only")

    def test_secret_never_hosted_even_with_consent(self):
        self.store.record_consent("host", "project", True, "2026-01-01T00:00:00Z")
        hosted = type("Hosted", (), {})()
        hosted.id = "host"
        hosted.kind = "openai_compat"
        hosted.model = "host"
        hosted.allowed_data_classes = ("secret",)
        hosted.paid = False
        hosted.daily_request_limit = 50
        hosted.timeout_s = 10
        hosted.max_tokens = 100
        hosted.available = lambda: True
        local = StubProvider()
        router = ModelRouter(GatewayConfig(False, "auto", ()), self.store, providers=[hosted, local])
        self.assertEqual(router.select_provider("secret").kind, "llama_cpp")

    def test_phase7_routes_local_only_and_safe_provider_metadata(self):
        routes = {r.path: r for r in api.app.routes if isinstance(r, APIRoute)}
        for path in ("", "/providers", "/consents"):
            if path:
                self.assertIn(path, routes)
                self.assertTrue(any(d.dependency is api._local_only for d in routes[path].dependencies))

    def test_providers_api_safe_metadata_no_key_value(self):
        os.environ["AEGIS_DATA_DIR"] = str(self.root / "appdata")
        spec = ProviderConfig("host", "openai_compat", "https://example.invalid", "model",
                              ("public", "project"), True, 50, "SECRET_ENV", 10, 512, 2_000_000)
        os.environ["SECRET_ENV"] = "do-not-return"
        fake = type("FakeProvider", (), {})()
        fake.id = "host"
        fake.kind = "openai_compat"
        fake.model = "model"
        fake.allowed_data_classes = ("public", "project")
        fake.paid = True
        fake.daily_request_limit = 50
        fake.available = lambda: True
        with patch("aegis.api.load_config", return_value=GatewayConfig(False, "auto", (spec,))), \
             patch("aegis.api.provider_from_config", return_value=fake):
            response = api.api_providers()
        rendered = str(response)
        self.assertIn("has_key", rendered)
        self.assertNotIn("do-not-return", rendered)
        self.assertNotIn("SECRET_ENV", rendered)

    def test_unknown_provider_consent_is_not_found(self):
        request = api.ConsentRequest(provider_id="missing", data_class="project", granted=True,
                                     terms_reviewed_at="2026-01-01T00:00:00Z")
        with patch("aegis.api.load_config", return_value=GatewayConfig(False, "auto", ())):
            with self.assertRaises(HTTPException) as ctx:
                api.api_record_consent(request)
        self.assertIn(ctx.exception.status_code, (400, 404))

    def test_task_top_level_extra_fields_rejected(self):
        with self.assertRaises(ValidationError):
            api.TaskCreateRequest(kind="project_health", workspace_id="test",
                                  inputs={}, path="/tmp")
        with self.assertRaises(ValidationError):
            api.TaskCreateRequest(kind="project_health", workspace_id="test",
                                  inputs={}, approved=True)


class TestPhase7bPHR(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.workspace = base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text("# Test\n", encoding="utf-8")
        (self.workspace / "LICENSE").write_text("MIT License", encoding="utf-8")
        (self.workspace / "requirements.txt").write_text("fastapi==1\n", encoding="utf-8")
        (self.workspace / "tests").mkdir()
        (self.workspace / "tests" / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
        (self.workspace / ".env").write_text("TOP_SECRET=do-not-send\n", encoding="utf-8")
        (self.workspace / "config.txt").write_text('token = "ghp_NEVER_SEND_THIS"\n', encoding="utf-8")
        os.environ["AEGIS_DATA_DIR"] = str(base / "appdata")
        self.store = TaskStore(base / "tasks.sqlite3")
        self.addCleanup(self.store.close)
        self.engine = TaskEngine(self.store)
        self.guardian = GuardianV2(self.store, Policy(self.workspace),
                                   workspace_resolver=lambda _id: self.workspace)

    def test_model_summary_valid_and_audit(self):
        local = ProviderConfig("local", "llama_cpp", "", "stub", ("public","project","personal"), False, 200, None, 10, 512, 2_000_000)
        config = GatewayConfig(False, "auto", (local,))

        class FakeRouter:
            def __init__(self, *args, **kwargs): pass
            def call(self, request, **kwargs):
                self.request = request
                return {"summary": "A concise project summary."}, ProviderInfo("local", "llama_cpp", "stub")

        with patch("aegis.gateway.config.load_config", return_value=config), \
             patch("aegis.gateway.router.ModelRouter", FakeRouter):
            result = start_project_health(self.engine, self.store, self.guardian,
                                          "test", self.workspace, model_summary=True)
        text = result["_txt"]
        self.assertIn("UNVERIFIED", text)
        self.assertIn("A concise project summary.", text)
        events = [e.payload for e in self.store.get_events(result["task"].id) if e.event_type == "model_call"]
        self.assertTrue(events)
        self.assertIn("request_hash", events[-1])
        self.assertNotIn("ghp_", " ".join(str(v) for v in events[-1].values()))

    def test_model_summary_invalid_response_falls_back(self):
        local = ProviderConfig("local", "llama_cpp", "", "stub", ("public","project","personal"), False, 200, None, 10, 512, 2_000_000)
        config = GatewayConfig(False, "auto", (local,))

        class FakeRouter:
            def __init__(self, *args, **kwargs): pass
            def call(self, request, **kwargs): return {"summary": "x" * 1501}, ProviderInfo("local", "llama_cpp", "stub")

        with patch("aegis.gateway.config.load_config", return_value=config), \
             patch("aegis.gateway.router.ModelRouter", FakeRouter):
            result = start_project_health(self.engine, self.store, self.guardian,
                                          "test", self.workspace, model_summary=True)
        self.assertIn("Model summary unavailable: invalid model response", result["_txt"])

    def test_hosted_only_no_consent_does_not_call_and_falls_back(self):
        hosted = ProviderConfig("host", "openai_compat", "https://example.invalid", "host-model", ("public","project"), True, 50, "KEY", 10, 512, 2_000_000)
        config = GatewayConfig(True, "hosted_only", (hosted,))

        class FakeRouter:
            def __init__(self, *args, **kwargs): pass
            def call(self, request, **kwargs):
                raise AssertionError("hosted provider must not be called")

        with patch("aegis.gateway.config.load_config", return_value=config), \
             patch("aegis.gateway.router.ModelRouter", FakeRouter):
            result = start_project_health(self.engine, self.store, self.guardian,
                                          "test", self.workspace, model_summary=True)
        self.assertIn("no hosted consent", result["_txt"].lower())

    def test_task_input_validation(self):
        with self.assertRaises(Exception):
            api.TaskCreateRequest(kind="project_health", workspace_id="test", inputs={"unknown": True})
        with self.assertRaises(Exception):
            api.TaskCreateRequest(kind="project_health", workspace_id="test", inputs={"model_summary": "yes"})
        self.assertFalse(api.TaskCreateRequest(kind="project_health", workspace_id="test",
                                               inputs={"model_summary": False}).inputs["model_summary"])


if __name__ == "__main__":
    unittest.main()
