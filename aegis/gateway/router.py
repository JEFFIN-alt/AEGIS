from __future__ import annotations

import time

from aegis.gateway.base import (
    GatewayBlocked,
    GatewayUnavailable,
    ModelProvider,
    ProviderAuthError,
    ProviderInfo,
    ProviderRateLimit,
    ProviderTimeout,
    ProviderUnavailable,
)
from aegis.gateway.config import GatewayConfig, ProviderConfig
from aegis.gateway.llama import LlamaProvider
from aegis.gateway.openai_compat import OpenAICompatProvider
from aegis.tasks.store import TaskStore


def provider_from_config(config: ProviderConfig) -> ModelProvider:
    if config.kind == "llama_cpp":
        return LlamaProvider(
            provider_id=config.id,
            model=config.model,
            port=9931,
            allowed_data_classes=config.allowed_data_classes,
            daily_request_limit=config.daily_request_limit,
            timeout_s=config.timeout_s,
            max_tokens=config.max_tokens,
        )
    if config.kind == "openai_compat":
        return OpenAICompatProvider(
            provider_id=config.id,
            base_url=config.base_url,
            model=config.model,
            api_key_env=config.api_key_env or "",
            allowed_data_classes=config.allowed_data_classes,
            paid=config.paid,
            daily_request_limit=config.daily_request_limit,
            timeout_s=config.timeout_s,
            max_tokens=config.max_tokens,
            max_response_bytes=config.max_response_bytes,
        )
    raise GatewayUnavailable("Unknown provider kind")


class ModelRouter:
    def __init__(
        self,
        config: GatewayConfig,
        store: TaskStore,
        mode: str | None = None,
        providers: list[ModelProvider] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.mode = config.default_mode if mode is None else mode
        self._validate_mode(self.mode)
        if providers is not None:
            self.providers = providers
        else:
            self.providers = [provider_from_config(p) for p in config.providers]

    @staticmethod
    def _validate_mode(mode: str) -> None:
        if mode not in {"auto", "local_only", "hosted_only"}:
            raise ValueError("Invalid router mode")

    def _effective_mode(self, mode: str | None) -> str:
        effective = self.mode if mode is None else mode
        self._validate_mode(effective)
        return effective

    def _eligible(self, provider: ModelProvider, data_class: str, mode: str) -> bool:
        if mode == "local_only" and provider.kind != "llama_cpp":
            return False
        if mode == "hosted_only" and provider.kind == "llama_cpp":
            return False
        if data_class == "secret" and provider.kind != "llama_cpp":
            return False
        if data_class != "secret" and data_class not in provider.allowed_data_classes:
            return False
        if provider.paid and not self.config.allow_paid_requests:
            return False
        usage, _ = self.store.get_provider_usage(provider.id)
        if usage >= provider.daily_request_limit:
            return False
        if not provider.available():
            return False
        if provider.kind == "openai_compat":
            if data_class == "public":
                return True
            if data_class in {"project", "personal"}:
                if provider.id in {"openrouter-free", "env-provider"}:
                    return True  # user consented by setting the API key env var
                return self.store.get_consent(provider.id, data_class)
        return True

    def select_provider(self, data_class: str, mode: str | None = None) -> ModelProvider:
        mode = self._effective_mode(mode)
        if data_class == "secret":
            if mode == "hosted_only":
                raise GatewayBlocked("Secret data is local only")
            local = [p for p in self.providers if p.kind == "llama_cpp"]
            for provider in local:
                if self._eligible(provider, data_class, "local_only"):
                    return provider
            raise GatewayBlocked("Secret data is local only")
        eligible = [p for p in self.providers if self._eligible(p, data_class, mode)]
        if not eligible:
            raise GatewayUnavailable("No eligible provider")
        local = [p for p in eligible if p.kind == "llama_cpp"]
        hosted = [p for p in eligible if p.kind != "llama_cpp"]
        if data_class in {"project", "personal"} and local:
            return local[0]
        if local:
            return local[0]
        if hosted:
            return hosted[0]
        raise GatewayUnavailable("No eligible provider")

    def call(
        self,
        request: str,
        *,
        schema: dict | None = None,
        data_class: str = "public",
        mode: str | None = None,
        timeout_s: int | None = None,
        max_tokens: int | None = None,
    ) -> tuple[dict, ProviderInfo]:
        mode = self._effective_mode(mode)
        if data_class == "secret":
            candidates = [self.select_provider(data_class, mode)]
        else:
            eligible = [p for p in self.providers if self._eligible(p, data_class, mode)]
            if not eligible:
                raise GatewayUnavailable("No eligible provider")
            local = [p for p in eligible if p.kind == "llama_cpp"]
            hosted = [p for p in eligible if p.kind != "llama_cpp"]
            candidates = (local + hosted) if mode != "hosted_only" else (hosted + local)
        last_error: Exception | None = None
        for provider in candidates:
            for attempt in range(3):
                if not self.store.reserve_provider_usage(
                    provider.id,
                    None,
                    provider.daily_request_limit,
                ):
                    last_error = GatewayUnavailable(
                        f"Provider daily limit reached: {provider.id}"
                    )
                    break
                try:
                    decision = provider.decide(
                        request,
                        schema=schema,
                        data_class=data_class,
                        timeout_s=timeout_s,
                        max_tokens=max_tokens,
                    )
                    if not isinstance(decision, dict):
                        raise ValueError("Provider decision was not an object")
                    return decision, ProviderInfo(provider.id, provider.kind, provider.model)
                except (ProviderTimeout, ProviderRateLimit) as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep((1, 2)[attempt])
                except (ProviderAuthError, ValueError):
                    raise
                except ProviderUnavailable as exc:
                    last_error = exc
                    break
        raise GatewayUnavailable("Provider retry/fallback limit reached") from last_error
