"""AEGIS V0.2: one bounded, validated model decision; no autonomous tool loop.

Only 'answer', 'list_tools' or an explicitly fictional demonstration are allowed.
The model does not choose file paths, supply tool parameters, or authorize actions.
"""
import json
from http.client import HTTPException
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .funding import build_registry, run_offline_demo
from .guardian import Policy

_ALLOWED_ACTIONS = ("answer", "list_tools", "offline_demo")

DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(_ALLOWED_ACTIONS)},
        "message": {"type": "string", "maxLength": 2000},
    },
    "required": ["action", "message"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = (
    "You are AEGIS V0.2, an experimental local-first assistant. "
    "Your task is to select exactly one action as a JSON object. "
    "Use 'list_tools' to describe installed capabilities, or 'offline_demo' "
    "ONLY to run a clearly fictional school-funding workflow demonstration. "
    "For other requests, use 'answer'. Explain honestly that real browsing, "
    "email, coding execution and factual funding discovery are not yet available. "
    "Never claim a fictional source is real. Never claim an email was sent. "
    "You cannot approve actions or execute arbitrary tools."
)

class BrainError(RuntimeError):
    """Model or model-decision failure."""

class InvalidModelResponse(BrainError):
    """The local server responded, but its output could not be validated."""

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class Backend(Protocol):
    def decide(self, request: str) -> Any: ...

@dataclass(frozen=True)
class ScriptedBackend:
    """Test-only backend; never claim it is an AI model."""
    decision: Any

    def decide(self, request: str) -> Any:
        return self.decision

@dataclass(frozen=True)
class LlamaServerBackend:
    """Only connects to a local llama-server; does not use cloud endpoints."""
    port: int = 9931
    timeout_s: int = 90

    def __post_init__(self):
        if not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("Invalid local model port")

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _request(self, path: str, data: dict | None = None) -> dict:
        method = 'GET' if data is None else 'POST'
        payload = None if data is None else json.dumps(data).encode('utf-8')
        req = Request(self.base + path, data=payload, method=method,
                      headers={"Content-Type": "application/json"})
        try:
            # Keep local model requests on loopback, including untrusted excerpts.
            opener = build_opener(ProxyHandler({}), _NoRedirect)
            with opener.open(req, timeout=self.timeout_s) as response:
                raw = response.read(2_000_000)
        except (HTTPError, URLError, HTTPException, TimeoutError, OSError, ValueError) as exc:
            raise BrainError(f"Local model request failed: {type(exc).__name__}") from exc
        try:
            result = json.loads(raw.decode('utf-8'))
        except ValueError as exc:
            raise InvalidModelResponse("Invalid model-server JSON") from exc
        if not isinstance(result, dict):
            raise InvalidModelResponse("Unexpected model-server response")
        return result

    def model_id(self) -> str:
        response = self._request('/v1/models')
        models = response.get('data')
        if models == []:
            raise BrainError("No model is loaded on localhost")
        if (not isinstance(models, list) or not isinstance(models[0], dict)
                or not isinstance(models[0].get('id'), str) or not models[0]['id'].strip()):
            raise InvalidModelResponse("Invalid local model list")
        return models[0]['id']

    def decide(self, request: str) -> Any:
        model_id = self.model_id()
        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": request},
            ],
            "temperature": 0,
            "max_tokens": 256,
            "stream": False,
            "response_format": {"type": "json_schema", "schema": DECISION_SCHEMA},
        }
        result = self._request('/v1/chat/completions', payload)
        try:
            content = result['choices'][0]['message']['content']
            if not isinstance(content, str):
                raise TypeError('Model content was not text')
            return json.loads(content)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise BrainError("Model did not return a JSON decision") from exc


def validate_decision(candidate: Any) -> dict[str, str]:
    """Enforce the same restrictions independently of model-side JSON grammar."""
    if (not isinstance(candidate, dict)
        or set(candidate) != {"action", "message"}
        or candidate.get('action') not in _ALLOWED_ACTIONS
        or not isinstance(candidate.get('message'), str)
        or len(candidate['message']) > 2000):
        raise BrainError("Model decision rejected by the application")
    return candidate


def run_once(prompt: str, backend: Backend, workspace: Path, fixture: Path) -> dict[str, Any]:
    """At most one approved action; tool permissions never come from the model."""
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 2000:
        raise ValueError("Prompt must be 1-2000 characters")
    decision = validate_decision(backend.decide(prompt))
    action = decision['action']
    if action == 'answer':
        return {"action": action, "message": decision['message'], "result": None}
    if action == 'list_tools':
        registry = build_registry(Policy(workspace))
        return {"action": action, "message": "Installed prototype tools (not all AI-accessible).",
                "result": registry.describe()}
    # Never accept model-provided paths, source URLs, recipients or approvals.
    demo = run_offline_demo(workspace, fixture)
    return {"action": action, "message": "Synthetic demonstration only: no real funders or emails.",
            "result": demo}
