"""Registered functions with explicit risk tags and controlled execution."""
from dataclasses import dataclass
from typing import Any, Callable
from .guardian import Policy, Risk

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
