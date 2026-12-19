from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


class GatewayError(RuntimeError):
    pass


class ProviderUnavailable(GatewayError):
    pass


class ProviderAuthError(GatewayError):
    pass


class ProviderRateLimit(GatewayError):
    pass


class ProviderTimeout(GatewayError):
    pass


class GatewayBlocked(GatewayError):
    pass


class GatewayUnavailable(GatewayError):
    pass


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    kind: str
    model: str


class ModelProvider(ABC):
    id: str
    kind: str
    model: str
    allowed_data_classes: tuple[str, ...]
    paid: bool
    daily_request_limit: int
    timeout_s: int
    max_tokens: int

    @abstractmethod
    def available(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def decide(
        self,
        request: str,
        *,
        schema: dict | None = None,
        data_class: str = "public",
        timeout_s: int | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        raise NotImplementedError
