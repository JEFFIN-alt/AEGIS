from __future__ import annotations

import json
from typing import Any

from aegis.brain import LlamaServerBackend
from aegis.gateway.base import GatewayError, ModelProvider, ProviderUnavailable


class LlamaProvider(ModelProvider):
    def __init__(
        self,
        provider_id: str = "local-llama",
        model: str = "local",
        port: int = 9931,
        allowed_data_classes: tuple[str, ...] = ("public", "project", "personal"),
        daily_request_limit: int = 200,
        timeout_s: int = 60,
        max_tokens: int = 512,
    ) -> None:
        self.id = provider_id
        self.kind = "llama_cpp"
        self.model = model
        self.allowed_data_classes = allowed_data_classes
        self.paid = False
        self.daily_request_limit = daily_request_limit
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.backend = LlamaServerBackend(port=port, timeout_s=timeout_s)

    def available(self) -> bool:
        try:
            self.backend.model_id()
            return True
        except Exception:
            return False

    def decide(
        self,
        request: str,
        *,
        schema: dict | None = None,
        data_class: str = "public",
        timeout_s: int | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        try:
            model = self.backend.model_id()
            payload: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": request}],
                "temperature": 0,
                "max_tokens": min(max_tokens or self.max_tokens, 512),
                "stream": False,
            }
            if schema is not None:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "decision", "strict": True, "schema": schema},
                }
            result = self.backend._request("/v1/chat/completions", payload)
            content = result["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise GatewayError("Provider returned non-text content")
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise GatewayError("Provider decision was not an object")
            return parsed
        except GatewayError:
            raise
        except Exception as exc:
            raise ProviderUnavailable("Local llama provider unavailable") from exc
