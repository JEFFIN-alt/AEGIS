from __future__ import annotations

import json
from typing import Any

from aegis.brain import InvalidModelResponse, LlamaServerBackend
from aegis.gateway.base import GatewayError, ModelProvider, ProviderUnavailable


class LlamaProvider(ModelProvider):
    def __init__(
        self,
        provider_id: str = "local-llama",
        model: str = "local",
        port: int = 9931,
        allowed_data_classes: tuple[str, ...] = ("public", "project", "personal", "secret"),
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
        self._cached_model: str | None = None

    def available(self) -> bool:
        try:
            self._cached_model = self.backend.model_id()
            self.model = self._cached_model
            return True
        except InvalidModelResponse:
            raise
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
            envelope = None
            try:
                candidate = json.loads(request)
                if isinstance(candidate, dict) and candidate.get("__aegis_gateway__") is True:
                    envelope = candidate
            except (TypeError, ValueError):
                envelope = None
            model = self._cached_model or self.backend.model_id()
            payload: dict[str, Any] = {
                "model": model,
                "messages": (
                    envelope["messages"]
                    if envelope is not None
                    else [{"role": "user", "content": request}]
                ),
                "temperature": 0,
                "max_tokens": min(
                    (envelope or {}).get("max_tokens", max_tokens or self.max_tokens),
                    512,
                ),
                "stream": False,
            }
            selected_schema = envelope.get("schema") if envelope is not None else schema
            if selected_schema is not None:
                payload["response_format"] = {
                    "type": "json_schema", "json_schema": {
                        "name": "decision", "strict": True, "schema": selected_schema
                    },
                }
            result = self.backend._request("/v1/chat/completions", payload)
            try:
                message = result["choices"][0]["message"]
                if not isinstance(message, dict) or message.get("tool_calls"):
                    raise TypeError("Provider returned a non-text decision")
                content = message["content"]
                if not isinstance(content, str):
                    raise TypeError("Provider returned non-text content")
                parsed = json.loads(content)
                if not isinstance(parsed, dict):
                    raise TypeError("Provider decision was not an object")
                return parsed
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise InvalidModelResponse("Local model decision was invalid") from exc
        except InvalidModelResponse:
            raise
        except GatewayError:
            raise
        except Exception as exc:
            raise ProviderUnavailable("Local llama provider unavailable") from exc
