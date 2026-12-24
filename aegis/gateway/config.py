from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from aegis.appdata import get_app_data_dir


@dataclass(frozen=True)
class ProviderConfig:
    id: str
    kind: str
    base_url: str
    model: str
    allowed_data_classes: tuple[str, ...]
    paid: bool
    daily_request_limit: int
    api_key_env: str | None
    timeout_s: int
    max_tokens: int
    max_response_bytes: int


@dataclass(frozen=True)
class GatewayConfig:
    allow_paid_requests: bool
    default_mode: str
    providers: tuple[ProviderConfig, ...]


def providers_file() -> Path:
    override = os.getenv("AEGIS_PROVIDERS_FILE")
    return Path(override).expanduser() if override else get_app_data_dir() / "providers.toml"


def _env_providers() -> tuple[ProviderConfig, ...]:
    """Zero-config free/hosted provider from environment. Key never stored in files."""
    out = []
    if os.getenv("OPENROUTER_API_KEY"):
        out.append(ProviderConfig(
            id="openrouter-free", kind="openai_compat",
            base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api"),
            model=os.getenv("OPENROUTER_MODEL", "openrouter/free"),
            allowed_data_classes=("public", "personal"), paid=False,
            daily_request_limit=int(os.getenv("OPENROUTER_DAILY_LIMIT", "50")),
            api_key_env="OPENROUTER_API_KEY", timeout_s=60, max_tokens=512,
            max_response_bytes=2_000_000))
    if os.getenv("AEGIS_API_KEY") and os.getenv("AEGIS_BASE_URL") and os.getenv("AEGIS_MODEL"):
        out.append(ProviderConfig(
            id="env-provider", kind="openai_compat",
            base_url=os.environ["AEGIS_BASE_URL"], model=os.environ["AEGIS_MODEL"],
            allowed_data_classes=("public", "personal"),
            paid=os.getenv("AEGIS_PROVIDER_PAID", "0") == "1",
            daily_request_limit=int(os.getenv("AEGIS_DAILY_LIMIT", "50")),
            api_key_env="AEGIS_API_KEY", timeout_s=60, max_tokens=512,
            max_response_bytes=2_000_000))
    return tuple(out)


def load_config() -> GatewayConfig:
    path = providers_file()
    if not path.is_file():
        return GatewayConfig(False, "auto", _env_providers())
    with path.open("rb") as file:
        data = tomllib.load(file)
    allow_paid = bool(data.get("allow_paid_requests", False))
    mode = str(data.get("default_mode", "auto"))
    if mode not in {"auto", "local_only", "hosted_only"}:
        raise ValueError("Invalid default_mode")
    providers = []
    for item in data.get("providers", []):
        kind = item["kind"]
        hosted = kind == "openai_compat"
        defaults = ["public"] if hosted else ["public", "project", "personal", "secret"]
        providers.append(ProviderConfig(
            id=str(item["id"]),
            kind=kind,
            base_url=str(item.get("base_url", "")),
            model=str(item["model"]),
            allowed_data_classes=tuple(item.get("allowed_data_classes", defaults)),
            paid=bool(item.get("paid", True if hosted else False)),
            daily_request_limit=int(item.get("daily_request_limit", 50 if hosted else 200)),
            api_key_env=item.get("api_key_env"),
            timeout_s=int(item.get("timeout_s", 60)),
            max_tokens=int(item.get("max_tokens", 512)),
            max_response_bytes=int(item.get("max_response_bytes", 2_000_000)),
        ))
    return GatewayConfig(allow_paid, mode, tuple(providers) + _env_providers())
