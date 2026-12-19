"""Registered functions with explicit risk tags and controlled execution."""
from dataclasses import dataclass
from typing import Any, Callable
from datetime import datetime, timezone
from .guardian import Policy, Risk
from .tool_specs import (
    AuthorizationToken,
    ToolSpec,
    calculate_action_hash,
    validate_args,
)


class RegistryError(PermissionError):
    pass

@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    risk: Risk
    handler: Callable[..., Any]

class ToolRegistry:
    def __init__(self, policy: Policy):
        self.policy = policy
        self._tools: dict[str, Tool] = {}
        self._typed: dict[str, tuple[ToolSpec, Callable[..., Any]]] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool: {tool.name}")
        self._tools[tool.name] = tool

    def describe(self) -> list[dict[str, str]]:
        return [{"name": t.name, "description": t.description, "risk": t.risk}
                for t in self._tools.values()]

    def execute(self, name: str, *, approved: bool = False, **kwargs: Any) -> Any:
        tool = self._tools[name]
        self.policy.authorize(tool.risk, approved=approved)
        return tool.handler(**kwargs)

    def register_typed(self, spec: ToolSpec, handler: Callable[..., Any]) -> None:
        if spec.name in self._typed:
            raise ValueError("Duplicate typed tool")
        self._typed[spec.name] = (spec, handler)

    def execute_authorized(
        self,
        tool_name: str,
        args: dict[str, Any],
        token: AuthorizationToken,
        workspace_id: str,
    ) -> Any:
        registered = self._typed.get(tool_name)
        if registered is None:
            raise RegistryError("Unknown typed tool")
        if token is None:
            raise RegistryError("Authorization token is required")
        spec, handler = registered
        validated = validate_args(spec, args)
        normalized = validated.model_dump()
        action_hash = calculate_action_hash(
            spec.name,
            spec.version,
            normalized,
            workspace_id,
            spec.data_class,
            spec.risk,
        )
        if token.tool_name != spec.name or token.tool_version != spec.version:
            raise RegistryError("Token tool mismatch")
        if token.workspace_id != workspace_id or token.action_hash != action_hash:
            raise RegistryError("Token context mismatch")
        try:
            expires = datetime.fromisoformat(token.expires_at.replace("Z", "+00:00"))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError) as exc:
            raise RegistryError("Invalid token expiry") from exc
        if expires <= datetime.now(timezone.utc):
            raise RegistryError("Authorization token expired")
        return handler(**normalized)
