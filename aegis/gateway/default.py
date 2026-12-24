from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from aegis.gateway.config import GatewayConfig, load_config
from aegis.gateway.base import GatewayUnavailable
from aegis.gateway.llama import LlamaProvider
from aegis.gateway.router import ModelRouter, provider_from_config
from aegis.tasks.store import TaskStore
from aegis.appdata import get_app_data_dir


def _load_config_safely() -> GatewayConfig:
    """Load provider configuration, treating an unavailable app-data directory as empty."""
    try:
        return load_config()
    except OSError:
        return GatewayConfig(False, "auto", ())


def get_default_router(store: TaskStore | None = None) -> ModelRouter:
    owns_store = store is None
    if store is None:
        configured = os.getenv("AEGIS_TASKS_DB")
        if configured:
            store = TaskStore(Path(configured))
        else:
            try:
                store = TaskStore(get_app_data_dir() / "tasks.sqlite3")
            except (OSError, sqlite3.Error):
                store = TaskStore(":memory:")
    router = ModelRouter(_load_config_safely(), store)
    if owns_store:
        setattr(router, "_owned_store", store)
    return router


def get_local_router(
    store: TaskStore | None = None,
    *,
    port: int = 9931,
    timeout_s: int = 90,
) -> ModelRouter:
    """Return a local-only router, retaining a testable local fallback."""
    owns_store = store is None
    if store is None:
        configured = os.getenv("AEGIS_TASKS_DB")
        if configured:
            store = TaskStore(Path(configured))
        else:
            try:
                store = TaskStore(get_app_data_dir() / "tasks.sqlite3")
            except (OSError, sqlite3.Error):
                store = TaskStore(":memory:")
    config = _load_config_safely()
    local_specs = [spec for spec in config.providers if spec.kind == "llama_cpp"]
    if local_specs:
        providers = [provider_from_config(spec) for spec in local_specs]
    elif config.providers:
        providers = []
    else:
        providers = [
            LlamaProvider(
                provider_id="local-llama",
                port=port,
                timeout_s=timeout_s,
            )
        ]
    router = ModelRouter(config, store, mode="local_only", providers=providers)
    if owns_store:
        setattr(router, "_owned_store", store)
    return router


def local_gateway_decide(
    request: str,
    *,
    system_prompt: str,
    schema: dict,
    max_tokens: int,
    messages: list[dict[str, str]] | None = None,
    timeout_s: int = 90,
    port: int = 9931,
    required_model_substring: str | None = None,
) -> dict:
    """Invoke a local model through ModelRouter with a bounded payload envelope."""
    envelope = {
        "__aegis_gateway__": True,
        "system_prompt": system_prompt,
        "messages": messages or [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": request},
        ],
        "schema": schema,
        "max_tokens": max_tokens,
    }
    router = get_local_router(port=port, timeout_s=timeout_s)
    try:
        try:
            decision, provider = router.call(
                json.dumps(envelope, ensure_ascii=False),
                data_class="public",
                mode="local_only",
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            )
            if (
                required_model_substring is not None
                and required_model_substring.casefold() not in provider.model.casefold()
            ):
                from aegis.brain import BrainError

                raise BrainError(
                    f"Expected local model containing {required_model_substring}"
                )
            return decision
        except GatewayUnavailable as exc:
            from aegis.brain import BrainError

            raise BrainError("Local model unavailable") from exc
    finally:
        owned = getattr(router, "_owned_store", None)
        if owned is not None:
            owned.close()


def gateway_decide(request, *, system_prompt, schema, max_tokens=512, messages=None, timeout_s=60):
    """Chat via gateway: configured hosted (e.g. OpenRouter free) or local llama fallback."""
    envelope = {"__aegis_gateway__": True, "system_prompt": system_prompt,
                "messages": messages or [{"role": "system", "content": system_prompt},
                                         {"role": "user", "content": request}],
                "schema": schema, "max_tokens": max_tokens}
    payload = json.dumps(envelope, ensure_ascii=False)
    router = get_default_router()
    try:
        if router.providers:
            try:
                decision, _info = router.call(payload, data_class="personal",
                                              max_tokens=max_tokens, timeout_s=timeout_s)
                return decision
            except Exception as exc:
                if type(exc).__name__ == "InvalidModelResponse":
                    raise
                pass  # fall through to local
    finally:
        owned = getattr(router, "_owned_store", None)
        if owned is not None:
            owned.close()
    return local_gateway_decide(request, system_prompt=system_prompt, schema=schema,
                                max_tokens=max_tokens, messages=messages, timeout_s=90)
