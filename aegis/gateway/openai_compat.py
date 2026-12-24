from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from aegis.gateway.base import (
    GatewayBlocked,
    ModelProvider,
    ProviderAuthError,
    ProviderUnavailable,
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class OpenAICompatProvider(ModelProvider):
    def __init__(
        self,
        provider_id: str,
        base_url: str,
        model: str,
        api_key_env: str,
        allowed_data_classes: tuple[str, ...] = ("public",),
        paid: bool = True,
        daily_request_limit: int = 50,
        timeout_s: int = 60,
        max_tokens: int = 512,
        max_response_bytes: int = 2_000_000,
    ) -> None:
        self.id = provider_id
        self.kind = "openai_compat"
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env
        self.allowed_data_classes = allowed_data_classes
        self.paid = paid
        self.daily_request_limit = daily_request_limit
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.max_response_bytes = max_response_bytes

    def available(self) -> bool:
        return bool(self.api_key_env and os.getenv(self.api_key_env))

    def decide(
        self,
        request: str,
        *,
        schema: dict | None = None,
        data_class: str = "public",
        timeout_s: int | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        if data_class == "secret":
            raise GatewayBlocked("Secret data cannot be sent to a hosted provider")
        key = os.getenv(self.api_key_env) if self.api_key_env else None
        if not key:
            raise ProviderAuthError("Hosted provider API key unavailable")
        base = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        url = base + "/v1/chat/completions"
        messages = [{"role": "user", "content": request}]
        try:
            env = json.loads(request)
            if isinstance(env, dict) and env.get("__aegis_gateway__") and isinstance(env.get("messages"), list):
                messages = [m for m in env["messages"] if isinstance(m, dict) and m.get("role") in {"system","user","assistant"} and isinstance(m.get("content"), str)]
                if schema is None:
                    schema = env.get("schema")
        except ValueError:
            pass
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": min(max_tokens or self.max_tokens, 512),
            "stream": False,
        }
        if schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "decision", "strict": True, "schema": schema},
            }
        req = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            opener = build_opener(ProxyHandler({}), _NoRedirect)
            with opener.open(req, timeout=timeout_s or self.timeout_s) as response:
                raw = response.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                raise ProviderUnavailable("Hosted response exceeds bound")
            data = json.loads(raw.decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ProviderUnavailable("Hosted provider returned non-text content")
            try:
                parsed = json.loads(content)
            except ValueError:
                # Free models often ignore json_schema; wrap plain text as an answer.
                return {"action": "answer", "message": content[:2000]}
            if not isinstance(parsed, dict):
                return {"action": "answer", "message": str(parsed)[:2000]}
            return parsed
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, IndexError) as exc:
            raise ProviderUnavailable("Hosted provider request failed") from exc
