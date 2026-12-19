from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, ValidationError


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: str
    args_model: type[BaseModel]
    risk: Literal["read", "write", "external", "destructive"]
    data_class: Literal["public", "project", "personal", "secret"]
    workspace_scope: Literal["required", "optional", "none"]
    retry_safe: bool
    idempotency: Literal["supported", "unsupported"]
    summary: Callable[[BaseModel], str] | str


@dataclass(frozen=True)
class AuthorizationToken:
    proposal_id: str
    tool_name: str
    tool_version: str
    action_hash: str
    risk: str
    data_class: str
    workspace_id: str
    issued_at: str
    expires_at: str


def calculate_action_hash(
    tool_name: str,
    tool_version: str,
    args_dict: dict[str, Any],
    workspace_id: str | None,
    data_class: str,
    risk: str,
) -> str:
    payload = {
        "tool_name": tool_name,
        "tool_version": tool_version,
        "args": args_dict,
        "workspace_id": workspace_id,
        "data_class": data_class,
        "risk": risk,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_args(spec: ToolSpec, args_dict: dict[str, Any]) -> BaseModel:
    if not isinstance(args_dict, dict):
        raise ValueError("args must be an object")
    try:
        return spec.args_model.model_validate(args_dict)
    except ValidationError as exc:
        raise ValueError(f"Invalid arguments: {exc}") from exc


def deterministic_summary(spec: ToolSpec, validated_args: BaseModel) -> str:
    if callable(spec.summary):
        text = spec.summary(validated_args)
    else:
        text = spec.summary
    text = " ".join(str(text).split())
    if len(text) > 500:
        text = text[:497] + "..."
    return text
