"""Enforce permissions in deterministic code, not in the model prompt."""
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Risk = Literal["read", "write", "external"]

class PermissionDenied(PermissionError):
    pass

@dataclass(frozen=True)
class Policy:
    workspace: Path
    allow_writes: bool = True

    def authorize(self, risk: Risk, *, approved: bool = False) -> None:
        if risk == "read":
            return
        if risk == "write" and self.allow_writes:
            return
        # Only trusted caller code supplies this flag. Even "deny" is truthy.
        if risk == "external" and approved is True:
            return
        raise PermissionDenied(f"Operation of type {risk!r} is not authorized")

    def resolve_output(self, relative: str) -> Path:
        base = self.workspace.resolve()
        candidate = (base / relative).resolve()
        if not candidate.is_relative_to(base) or candidate == base:
            raise PermissionDenied("Output path is outside the designated workspace")
        return candidate
