"""AEGIS local-only development API. Do not expose publicly."""
import os
import re
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from .brain import BrainError, InvalidModelResponse, LlamaServerBackend, chat_reply, run_once
from . import studio
from .funding import build_registry, run_offline_demo
from .research_report import QwenPassageSelector, research_report
from .guardian import PermissionDenied, Policy
from .research import ResearchError, fetch_and_store, verify_quote
from .agent_research import LlamaResearchSelector, research_once

app = FastAPI(title="AEGIS", version="0.6.0-dev",
              description="Local-first tool prototype; research retrieval is user-invoked")
ROOT = Path(__file__).resolve().parents[1]


def workspace() -> Path:
    return Path(os.getenv("AEGIS_WORKSPACE", str(ROOT / "workspace")))


@app.get("/health")
def health():
    return {"status": "ok", "mode": "local_development", "model_loaded": False, "research_enabled": True}


@app.get("/tools")
def tools():
    # Research endpoints are explicit user actions, not model-callable tools yet.
    return {"tools": build_registry(Policy(workspace())).describe()}


@app.post("/demo/funding")
def demo_funding():
    return run_offline_demo(workspace(), ROOT / "fixtures" / "synthetic_funders.json")


class AgentRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


@app.get("/agent/status")
def agent_status():
    backend = LlamaServerBackend()
    try:
        model = backend.model_id()
        return {"connected": True, "model": model, "mode": "local_llama_server"}
    except BrainError:
        return {"connected": False, "model": None, "mode": "local_llama_server"}


@app.post("/agent/run")
def agent_run(request: AgentRequest):
    backend = LlamaServerBackend()
    try:
        return run_once(request.prompt, backend, workspace(),
                        ROOT / "fixtures" / "synthetic_funders.json")
    except BrainError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class FetchRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class ReportRequest(FetchRequest):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=600)
    use_model: StrictBool = False


@app.post("/research/report")
def create_report(request: ReportRequest):
    """The caller explicitly requests one URL and a new local report."""
    try:
        return research_report(request.url, request.question, Policy(workspace()), approved=True,
                               selector=QwenPassageSelector() if request.use_model else None)
    except ResearchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


class QuoteRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=50)
    quote: str = Field(min_length=12, max_length=1500)


@app.post("/research/fetch")
def research_fetch(request: FetchRequest):
    """Explicit developer-supplied HTTPS URL; never automatically model-selected."""
    try:
        return fetch_and_store(request.url, workspace())
    except ResearchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/research/verify")
def research_verify(request: QuoteRequest):
    try:
        return verify_quote(workspace(), request.source_id, request.quote)
    except ResearchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class AgentResearchRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    url: str = Field(min_length=1, max_length=2048)
    quote: str | None = Field(default=None, min_length=12, max_length=1500)


@app.post("/agent/research")
def agent_research(request: AgentResearchRequest):
    """One model-selected retrieval of an explicitly supplied URL.

    The model cannot provide or modify URLs, and sources are never model instructions.
    """
    try:
        return research_once(request.prompt, request.url,
                             LlamaResearchSelector(), workspace(), request.quote)
    except ResearchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except BrainError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _local_only(request: Request, response: Response):
    host = request.headers.get("host", "").lower()
    if (not request.client or request.client.host not in {"127.0.0.1", "::1"}
            or not re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?", host)
            or request.headers.get("origin", f"http://{host}") != f"http://{host}"
            or request.headers.get("sec-fetch-site") not in {None, "none", "same-origin"}):
        raise HTTPException(403, "Local requests only")
    if request.method == "POST" and request.headers.get("content-type", "").split(";")[0].lower() != "application/json":
        raise HTTPException(415, "Send JSON")
    response.headers["Cache-Control"] = "no-store"


LOCAL_ONLY = [Depends(_local_only)]


@app.get("/", dependencies=LOCAL_ONLY, include_in_schema=False)
def interface():
    return FileResponse(Path(__file__).with_name("index.html"), headers={
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                                   "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "Cache-Control": "no-store",
    })


@app.get("/ui.js", dependencies=LOCAL_ONLY, include_in_schema=False)
def script():
    return FileResponse(Path(__file__).with_name("ui.js"), media_type="text/javascript")


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=2000)
    message: str = Field(min_length=1, max_length=2000)


class ChatRequest(AgentRequest):
    model_config = ConfigDict(extra="forbid")
    history: list[ChatTurn] = Field(default_factory=list, max_length=2)


@app.post("/chat", dependencies=LOCAL_ONLY)
def chat(request: ChatRequest):
    try:
        return chat_reply(request.prompt, [turn.model_dump() for turn in request.history],
                          LlamaServerBackend(chat_only=True))
    except InvalidModelResponse as exc:
        raise HTTPException(502, "Invalid model reply. No action taken.") from exc
    except BrainError as exc:
        raise HTTPException(503, "Local model unavailable on port 9931. Help and Studio still work.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/studio/read", dependencies=LOCAL_ONLY)
def studio_read(request: studio.ReadRequest):
    try:
        return studio.read_pdf(Policy(workspace()), request.filename)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    except studio.StudioError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(400, "Could not read workspace PDF") from exc


@app.post("/studio/create", dependencies=LOCAL_ONLY)
def studio_create(request: studio.CreateRequest):
    try:
        return studio.create_document(Policy(workspace()), request)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    except (studio.StudioError, ResearchError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(400, "Could not create a workspace document") from exc
