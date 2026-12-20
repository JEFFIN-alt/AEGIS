import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.agent_gui import LlamaGuiSelector
from aegis.agent_research import LlamaResearchSelector
from aegis.brain import LlamaServerBackend, chat_reply
from aegis.gateway.base import GatewayBlocked, GatewayUnavailable, ProviderInfo, ProviderTimeout
from aegis.gateway.config import GatewayConfig, ProviderConfig, load_config
from aegis.gateway.default import get_default_router
from aegis.gateway.openai_compat import OpenAICompatProvider
from aegis.gateway.router import ModelRouter
from aegis.gui_exec import LlamaGuiExecSelector
from aegis.research_report import QwenPassageSelector
from aegis.tasks.store import TaskStore


class StubProvider:
    def __init__(
        self,
        provider_id: str,
        kind: str,
        *,
        allowed=("public", "project", "personal", "secret"),
        paid: bool = False,
        limit: int = 200,
        available: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.id = provider_id
        self.kind = kind
        self.model = f"{provider_id}-model"
        self.allowed_data_classes = allowed
        self.paid = paid
        self.daily_request_limit = limit
        self.timeout_s = 10
        self.max_tokens = 100
        self._available = available
        self.error = error

    def available(self):
        return self._available

    def decide(self, request, **kwargs):
        if self.error:
            raise self.error
        return {"ok": True}


class TestPhase10D5GatewayPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskStore(Path(self.tmp.name) / "tasks.sqlite3")
        self.addCleanup(self.store.close)

    def test_default_mode_is_used_and_explicit_mode_overrides(self):
        hosted = StubProvider("host", "openai_compat", allowed=("public",))
        local = StubProvider("local", "llama_cpp")
        router = ModelRouter(
            GatewayConfig(False, "hosted_only", ()), self.store,
            providers=[hosted, local],
        )
        self.assertEqual(router.select_provider("public").id, "host")
        self.assertEqual(router.select_provider("public", "local_only").id, "local")
        decision, info = router.call("hello", mode="local_only")
        self.assertEqual(decision, {"ok": True})
        self.assertEqual(info.id, "local")

    def test_mode_boundaries_and_secret_never_hosted(self):
        hosted = StubProvider("host", "openai_compat", allowed=("public", "secret"))
        local = StubProvider("local", "llama_cpp")
        router = ModelRouter(
            GatewayConfig(False, "auto", ()), self.store,
            providers=[hosted, local],
        )
        self.assertEqual(router.select_provider("public", "local_only").kind, "llama_cpp")
        self.assertEqual(router.select_provider("public", "hosted_only").kind, "openai_compat")
        self.assertEqual(router.select_provider("secret").kind, "llama_cpp")
        with self.assertRaises(GatewayBlocked):
            router.select_provider("secret", "hosted_only")
        with self.assertRaises(GatewayBlocked):
            OpenAICompatProvider("host", "https://example.invalid", "m", "KEY").decide(
                "secret", data_class="secret"
            )

    def test_project_personal_consent_grant_and_revoke_are_immediate(self):
        hosted = StubProvider("host", "openai_compat", allowed=("project", "personal"))
        router = ModelRouter(
            GatewayConfig(False, "hosted_only", ()), self.store,
            providers=[hosted],
        )
        with self.assertRaises(GatewayUnavailable):
            router.select_provider("project")
        self.store.record_consent("host", "project", True, "2026-01-01T00:00:00Z")
        self.assertEqual(router.select_provider("project").id, "host")
        self.store.record_consent("host", "project", False, "2026-01-02T00:00:00Z")
        with self.assertRaises(GatewayUnavailable):
            router.select_provider("project")
        with self.assertRaises(GatewayUnavailable):
            router.select_provider("personal")

    def test_paid_provider_requires_explicit_configuration(self):
        paid = StubProvider("paid", "openai_compat", allowed=("public",), paid=True)
        blocked = ModelRouter(
            GatewayConfig(False, "hosted_only", ()), self.store,
            providers=[paid],
        )
        with self.assertRaises(GatewayUnavailable):
            blocked.select_provider("public")
        enabled = ModelRouter(
            GatewayConfig(True, "hosted_only", ()), self.store,
            providers=[paid],
        )
        self.assertEqual(enabled.select_provider("public").id, "paid")

    def test_reservation_is_atomic_at_daily_limit(self):
        db = Path(self.tmp.name) / "concurrent.sqlite3"
        stores = [TaskStore(db), TaskStore(db)]
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(
                    lambda item: item.reserve_provider_usage("p", "2026-01-01", 1),
                    stores,
                ))
            self.assertEqual(sorted(results), [False, True])
            self.assertEqual(stores[0].get_provider_usage("p", "2026-01-01")[0], 1)
        finally:
            for store in stores:
                store.close()

    def test_retries_each_consume_one_atomic_attempt(self):
        provider = StubProvider(
            "local", "llama_cpp", limit=2,
            error=ProviderTimeout("temporary"),
        )
        router = ModelRouter(
            GatewayConfig(False, "local_only", ()), self.store,
            providers=[provider],
        )
        with patch("aegis.gateway.router.time.sleep"):
            with self.assertRaises(GatewayUnavailable):
                router.call("hello")
        self.assertEqual(self.store.get_provider_usage("local")[0], 2)

    def test_success_cannot_exceed_daily_limit(self):
        provider = StubProvider("local", "llama_cpp", limit=1)
        router = ModelRouter(
            GatewayConfig(False, "local_only", ()), self.store,
            providers=[provider],
        )
        router.call("one")
        with self.assertRaises(GatewayUnavailable):
            router.call("two")
        self.assertEqual(self.store.get_provider_usage("local")[0], 1)

    def test_default_router_uses_canonical_tasks_db_override(self):
        db = Path(self.tmp.name) / "canonical.sqlite3"
        providers = Path(self.tmp.name) / "providers.toml"
        providers.write_text("default_mode = 'local_only'\n", encoding="utf-8")
        with patch.dict(
            "os.environ",
            {"AEGIS_TASKS_DB": str(db), "AEGIS_PROVIDERS_FILE": str(providers)},
            clear=False,
        ):
            router = get_default_router()
        try:
            self.assertEqual(Path(router.store.db_path), db)
            self.assertEqual(router.mode, "local_only")
        finally:
            router.store.close()

    def test_model_entry_points_use_gateway_adapter(self):
        cases = (
            (LlamaGuiSelector().decide, "aegis.agent_gui.local_gateway_decide"),
            (LlamaResearchSelector().decide, "aegis.agent_research.local_gateway_decide"),
            (LlamaGuiExecSelector().decide, "aegis.gui_exec.local_gateway_decide"),
            (QwenPassageSelector().decide, "aegis.research_report.local_gateway_decide"),
        )
        for decide, target in cases:
            with self.subTest(target=target), patch(target, return_value={"ok": True}) as gateway:
                self.assertEqual(decide("request"), {"ok": True})
                gateway.assert_called_once()
                self.assertEqual(gateway.call_args.kwargs.get("max_tokens") in {64, 96, 128, 160}, True)

        with patch("aegis.gateway.default.local_gateway_decide", return_value={"ok": True}) as gateway:
            self.assertEqual(LlamaServerBackend().decide("request"), {"ok": True})
            gateway.assert_called_once()

    def test_chat_uses_gateway_router_with_explicit_local_mode(self):
        with patch(
            "aegis.gateway.default.ModelRouter.call",
            return_value=(
                {"action": "answer", "message": "gateway answer"},
                ProviderInfo("local", "llama_cpp", "local-model"),
            ),
        ) as call:
            self.assertEqual(
                chat_reply("hello", [], LlamaServerBackend(chat_only=True)),
                {"kind": "model", "message": "gateway answer"},
            )
        self.assertEqual(call.call_args.kwargs["mode"], "local_only")
        self.assertEqual(call.call_args.kwargs["data_class"], "public")

    def test_provider_config_defaults_secret_only_for_local(self):
        path = Path(self.tmp.name) / "providers.toml"
        path.write_text(
            "[[providers]]\n"
            "id = 'local'\n"
            "kind = 'llama_cpp'\n"
            "model = 'local'\n"
            "\n[[providers]]\n"
            "id = 'host'\n"
            "kind = 'openai_compat'\n"
            "model = 'host'\n",
            encoding="utf-8",
        )
        with patch.dict("os.environ", {"AEGIS_PROVIDERS_FILE": str(path)}, clear=False):
            config = load_config()
        self.assertIn("secret", config.providers[0].allowed_data_classes)
        self.assertNotIn("secret", config.providers[1].allowed_data_classes)


if __name__ == "__main__":
    unittest.main()
