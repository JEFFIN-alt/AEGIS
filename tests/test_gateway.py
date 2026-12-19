import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from aegis.gateway.base import (
    GatewayBlocked,
    GatewayUnavailable,
    ProviderAuthError,
    ProviderTimeout,
)
from aegis.gateway.config import GatewayConfig, ProviderConfig, load_config
from aegis.gateway.llama import LlamaProvider
from aegis.gateway.openai_compat import OpenAICompatProvider
from aegis.gateway.router import ModelRouter
from aegis.tasks.store import TaskStore
from aegis import api
from pydantic import ValidationError


class StubProvider:
    def __init__(self, provider_id, kind="llama_cpp", allowed=("public", "project", "personal"),
                 paid=False, limit=200, available=True, responses=None, error=None):
        self.id = provider_id
        self.kind = kind
        self.model = "stub-model"
        self.allowed_data_classes = allowed
        self.paid = paid
        self.daily_request_limit = limit
        self.timeout_s = 10
        self.max_tokens = 100
        self._available = available
        self.responses = list(responses or [{"ok": True}])
        self.error = error

    def available(self):
        return self._available

    def decide(self, request, **kwargs):
        if self.error:
            raise self.error
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


class TestGateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskStore(Path(self.tmp.name) / "tasks.sqlite3")
        self.addCleanup(self.store.close)

    def test_missing_config_returns_empty(self):
        with patch.dict("os.environ", {"AEGIS_PROVIDERS_FILE": str(Path(self.tmp.name) / "missing.toml")}):
            config = load_config()
        self.assertFalse(config.allow_paid_requests)
        self.assertEqual(config.providers, ())

    def test_secret_never_hosted(self):
        hosted = StubProvider("host", "openai_compat", allowed=("public", "secret"), paid=False)
        local = StubProvider("local", "llama_cpp", allowed=("public", "project", "personal", "secret"))
        router = ModelRouter(
            GatewayConfig(False, "auto", ()), self.store, providers=[hosted, local]
        )
        self.assertEqual(router.select_provider("secret").id, "local")

    def test_project_prefers_local_and_hosted_needs_consent(self):
        hosted = StubProvider("host", "openai_compat", allowed=("project",), paid=False)
        local = StubProvider("local", "llama_cpp")
        router = ModelRouter(
            GatewayConfig(False, "auto", ()), self.store, providers=[hosted, local]
        )
        self.assertEqual(router.select_provider("project").id, "local")
        self.store.record_consent("host", "project", True)
        local = StubProvider("local-off", "llama_cpp", available=False)
        hosted_router = ModelRouter(
            GatewayConfig(False, "hosted_only", ()), self.store,
            providers=[hosted, local]
        )
        self.assertEqual(hosted_router.select_provider("project", "hosted_only").id, "host")

    def test_public_paid_blocked_and_daily_limit(self):
        paid = StubProvider("paid", "openai_compat", allowed=("public",), paid=True)
        local = StubProvider("local", "llama_cpp")
        router = ModelRouter(GatewayConfig(False, "auto", ()), self.store, providers=[paid, local])
        self.assertEqual(router.select_provider("public").id, "local")
        free = StubProvider("free", "openai_compat", allowed=("public",), paid=False)
        router = ModelRouter(GatewayConfig(False, "hosted_only", ()), self.store, providers=[free])
        for _ in range(free.daily_request_limit):
            self.store.increment_provider_usage(free.id)
        with self.assertRaises(GatewayUnavailable):
            router.select_provider("public", "hosted_only")

    def test_modes(self):
        hosted = StubProvider("host", "openai_compat", allowed=("public",), paid=False)
        local = StubProvider("local", "llama_cpp")
        router = ModelRouter(GatewayConfig(False, "auto", ()), self.store, providers=[hosted, local])
        self.assertEqual(router.select_provider("public", "local_only").kind, "llama_cpp")
        self.assertEqual(router.select_provider("public", "hosted_only").kind, "openai_compat")

    def test_usage_increment_and_daily_reset(self):
        day1 = "2026-01-01"
        self.store.increment_provider_usage("p", day1)
        self.store.increment_provider_usage("p", day1)
        self.assertEqual(self.store.get_provider_usage("p", day1)[0], 2)
        self.assertEqual(self.store.get_provider_usage("p", "2026-01-02")[0], 0)

    def test_openai_missing_key_and_mocked_response(self):
        provider = OpenAICompatProvider("host", "https://example.invalid/v1", "model", "TEST_GATEWAY_KEY")
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ProviderAuthError):
                provider.decide("hello")
        response = {
            "choices": [{"message": {"content": json.dumps({"answer": "ok"})}}]
        }
        fake = unittest.mock.Mock()
        fake.__enter__ = unittest.mock.Mock(return_value=fake)
        fake.__exit__ = unittest.mock.Mock(return_value=False)
        fake.read.return_value = json.dumps(response).encode()
        with patch.dict("os.environ", {"TEST_GATEWAY_KEY": "not-a-real-key"}, clear=False), \
             patch("aegis.gateway.openai_compat.build_opener") as opener:
            opener.return_value.open.return_value = fake
            self.assertEqual(provider.decide("hello"), {"answer": "ok"})

    def test_llama_wrap(self):
        provider = LlamaProvider()
        with patch("aegis.gateway.llama.LlamaServerBackend.model_id", return_value="model"), \
             patch("aegis.gateway.llama.LlamaServerBackend._request", return_value={"choices": [{"message": {"content": '{"ok":true}'}}]}):
            self.assertTrue(provider.available())
            self.assertEqual(provider.decide("hello"), {"ok": True})

    def test_retries_and_fail_closed(self):
        provider = StubProvider("local", "llama_cpp", error=ProviderTimeout("timeout"))
        router = ModelRouter(GatewayConfig(False, "auto", ()), self.store, providers=[provider])
        with patch("aegis.gateway.router.time.sleep"):
            with self.assertRaises(Exception):
                router.call("hello")

    def test_consent_api_validation_and_local_only_routes(self):
        with self.assertRaises(ValidationError):
            api.ConsentRequest(provider_id="host", data_class="public", granted=True,
                               terms_reviewed_at="")
        routes = {r.path for r in api.app.routes}
        self.assertIn("/providers", routes)
        self.assertIn("/consents", routes)


if __name__ == "__main__":
    unittest.main()
