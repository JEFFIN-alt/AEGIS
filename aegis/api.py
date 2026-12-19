"""AEGIS local-only development API. Do not expose publicly."""

import os
import re
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .brain import (
    BrainError,
    InvalidModelResponse,
    LlamaServerBackend,
    chat_reply,
    run_once,
)
from . import studio
from .funding import build_registry, run_offline_demo
from .gui import GuiActionError, observe_gui
from .agent_gui import LlamaGuiSelector, gui_plan_once
from .gui_exec import LlamaGuiExecSelector, gui_action_once
from .research_report import QwenPassageSelector, research_report
from .guardian import PermissionDenied, Policy
from .research import ResearchError, fetch_and_store, verify_quote
from .agent_research import LlamaResearchSelector, research_once
from .guardian_v2 import GuardianV2
from .tasks.store import TaskStore
from .tool_specs import StrictModel, ToolSpec
from .registry import ToolRegistry


ROOT = Path(__file__).resolve().parents[1]


app = FastAPI(
    title="AEGIS",
    version="0.6.0-dev",
    description="Local-first tool prototype; research retrieval is user-invoked",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def workspace() -> Path:
    return Path(os.getenv("AEGIS_WORKSPACE", str(ROOT / "workspace")))


def task_store() -> TaskStore:
    return TaskStore(workspace() / "tasks.sqlite3")


# ---------------------------------------------------------
# LOCAL-ONLY SECURITY
# ---------------------------------------------------------

def _local_only(request: Request, response: Response):
    host = request.headers.get("host", "").lower()

    if (
        not request.client
        or request.client.host not in {"127.0.0.1", "::1"}
        or not re.fullmatch(
            r"(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?",
            host,
        )
        or request.headers.get("origin", f"http://{host}") != f"http://{host}"
        or request.headers.get("sec-fetch-site")
        not in {None, "none", "same-origin"}
    ):
        raise HTTPException(403, "Local requests only")

    if (
        request.method == "POST"
        and request.headers.get("content-type", "").split(";")[0].lower()
        != "application/json"
    ):
        raise HTTPException(415, "Send JSON")

    response.headers["Cache-Control"] = "no-store"


LOCAL_ONLY = [Depends(_local_only)]


# ---------------------------------------------------------
# API DOCUMENTATION — LOCAL ONLY
# ---------------------------------------------------------

@app.get("/openapi.json", dependencies=LOCAL_ONLY, include_in_schema=False)
def openapi():
    return get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )


@app.get("/docs", dependencies=LOCAL_ONLY, include_in_schema=False)
def docs():
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="AEGIS API Documentation",
    )


@app.get("/redoc", dependencies=LOCAL_ONLY, include_in_schema=False)
def redoc():
    return get_redoc_html(
        openapi_url="/openapi.json",
        title="AEGIS API Documentation",
    )


# ---------------------------------------------------------
# HEALTH AND TOOLS
# ---------------------------------------------------------

@app.get("/health", dependencies=LOCAL_ONLY)
def health():
    return {
        "status": "ok",
        "mode": "local_development",
        "model_loaded": False,
        "research_enabled": True,
    }


@app.get("/tools", dependencies=LOCAL_ONLY)
def tools():
    return {
        "tools": build_registry(Policy(workspace())).describe()
    }


# ---------------------------------------------------------
# GUI OBSERVATION (READ-ONLY)
# ---------------------------------------------------------

@app.get("/gui/observe", dependencies=LOCAL_ONLY)
def gui_observe():
    """Read-only foreground/top-level window metadata. No clicks or typing."""
    return observe_gui().to_dict()


# ---------------------------------------------------------
# AGENT GUI (BOUNDED DRY-RUN)
# ---------------------------------------------------------

class GuiAgentRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


@app.post("/agent/gui", dependencies=LOCAL_ONLY)
def agent_gui(request: GuiAgentRequest):
    """One bounded dry-run GUI planning step; never clicks or types."""
    try:
        return gui_plan_once(request.prompt, LlamaGuiSelector())
    except BrainError as exc:
        raise HTTPException(503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


# ---------------------------------------------------------
# AGENT GUI ACT (GUARDIAN-GATED, DRY-RUN BY DEFAULT)
# ---------------------------------------------------------

class GuiActRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    dry_run: StrictBool = True


@app.post("/agent/gui/act", dependencies=LOCAL_ONLY)
def agent_gui_act(request: GuiActRequest):
    """Dry-run GUI planning. Real execution requires the proposal system."""
    if not request.dry_run:
        raise HTTPException(
            410,
            "GUI execution requires the separate proposal/approval system",
        )
    try:
        return gui_action_once(
            request.prompt,
            LlamaGuiExecSelector(),
            workspace(),
            dry_run=request.dry_run,
        )
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    except GuiActionError as exc:
        raise HTTPException(422, str(exc)) from exc
    except BrainError as exc:
        raise HTTPException(503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


# ---------------------------------------------------------
# FUNDING DEMO
# ---------------------------------------------------------

@app.post("/demo/funding", dependencies=LOCAL_ONLY)
def demo_funding():
    return run_offline_demo(
        workspace(),
        ROOT / "fixtures" / "synthetic_funders.json",
    )


# ---------------------------------------------------------
# AGENT
# ---------------------------------------------------------

class AgentRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


@app.get("/agent/status", dependencies=LOCAL_ONLY)
def agent_status():
    backend = LlamaServerBackend()

    try:
        model = backend.model_id()

        return {
            "connected": True,
            "model": model,
            "mode": "local_llama_server",
        }

    except BrainError:
        return {
            "connected": False,
            "model": None,
            "mode": "local_llama_server",
        }


@app.post("/agent/run", dependencies=LOCAL_ONLY)
def agent_run(request: AgentRequest):
    backend = LlamaServerBackend()

    try:
        return run_once(
            request.prompt,
            backend,
            workspace(),
            ROOT / "fixtures" / "synthetic_funders.json",
        )

    except BrainError as exc:
        raise HTTPException(503, detail=str(exc)) from exc

    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


# ---------------------------------------------------------
# RESEARCH
# ---------------------------------------------------------

class FetchRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class ReportRequest(FetchRequest):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=600)
    use_model: StrictBool = False


@app.post("/research/report", dependencies=LOCAL_ONLY)
def create_report(request: ReportRequest):
    """The caller explicitly requests one URL and a new local report."""

    try:
        return research_report(
            request.url,
            request.question,
            Policy(workspace()),
            approved=True,
            selector=(
                QwenPassageSelector()
                if request.use_model
                else None
            ),
        )

    except ResearchError as exc:
        raise HTTPException(400, detail=str(exc)) from exc

    except PermissionDenied as exc:
        raise HTTPException(403, detail=str(exc)) from exc


@app.post("/research/fetch", dependencies=LOCAL_ONLY)
def research_fetch(request: FetchRequest):
    """Explicit developer-supplied HTTPS URL; never automatically model-selected."""

    try:
        return fetch_and_store(request.url, workspace())

    except ResearchError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


class QuoteRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=50)
    quote: str = Field(min_length=12, max_length=1500)


@app.post("/research/verify", dependencies=LOCAL_ONLY)
def research_verify(request: QuoteRequest):
    try:
        return verify_quote(
            workspace(),
            request.source_id,
            request.quote,
        )

    except ResearchError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


# ---------------------------------------------------------
# AGENT RESEARCH
# ---------------------------------------------------------

class AgentResearchRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    url: str = Field(min_length=1, max_length=2048)
    quote: str | None = Field(
        default=None,
        min_length=12,
        max_length=1500,
    )


@app.post("/agent/research", dependencies=LOCAL_ONLY)
def agent_research(request: AgentResearchRequest):
    """One model-selected retrieval of an explicitly supplied URL.

    The model cannot provide or modify URLs, and sources are never model instructions.
    """

    try:
        store_path = workspace() / "tasks.sqlite3"
        store = TaskStore(store_path)
        guardian = GuardianV2(
            store,
            Policy(workspace()),
            workspace_resolver=lambda _workspace_id: workspace(),
        )
        try:
            return research_once(
                request.prompt,
                request.url,
                LlamaResearchSelector(),
                workspace(),
                request.quote,
                guardian=guardian,
                workspace_id="default",
            )
        finally:
            store.close()

    except ResearchError as exc:
        raise HTTPException(400, detail=str(exc)) from exc

    except BrainError as exc:
        raise HTTPException(503, detail=str(exc)) from exc

    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


# ---------------------------------------------------------
# WEB INTERFACE
# ---------------------------------------------------------

@app.get("/", dependencies=LOCAL_ONLY, include_in_schema=False)
def interface():
    return FileResponse(
        Path(__file__).with_name("index.html"),
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; "
                "script-src 'self'; "
                "style-src 'unsafe-inline'; "
                "connect-src 'self'; "
                "frame-ancestors 'none'; "
                "base-uri 'none'; "
                "form-action 'none'"
            ),
            "Cache-Control": "no-store",
        },
    )


@app.get("/ui.js", dependencies=LOCAL_ONLY, include_in_schema=False)
def script():
    return FileResponse(
        Path(__file__).with_name("ui.js"),
        media_type="text/javascript",
    )


# ---------------------------------------------------------
# CHAT
# ---------------------------------------------------------

class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    message: str = Field(min_length=1, max_length=2000)


class ChatRequest(AgentRequest):
    model_config = ConfigDict(extra="forbid")

    history: list[ChatTurn] = Field(
        default_factory=list,
        max_length=2,
    )


@app.post("/chat", dependencies=LOCAL_ONLY)
def chat(request: ChatRequest):
    try:
        return chat_reply(
            request.prompt,
            [turn.model_dump() for turn in request.history],
            LlamaServerBackend(chat_only=True),
        )

    except InvalidModelResponse as exc:
        raise HTTPException(
            502,
            "Invalid model reply. No action taken.",
        ) from exc

    except BrainError as exc:
        raise HTTPException(
            503,
            "Local model unavailable on port 9931. Help and Studio still work.",
        ) from exc

    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class ProposalApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_destructive: StrictBool = False


class FetchUserUrlArgs(StrictModel):
    url: str


FETCH_USER_URL_SPEC = ToolSpec(
    name="fetch_user_url",
    version="1",
    args_model=FetchUserUrlArgs,
    risk="external",
    data_class="public",
    workspace_scope="none",
    retry_safe=False,
    idempotency="unsupported",
    summary=lambda args: f"Fetch explicitly supplied public HTTPS URL {args.url}",
)


@app.get("/proposals/{proposal_id}", dependencies=LOCAL_ONLY)
def get_proposal(proposal_id: str):
    store = task_store()
    try:
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise HTTPException(404, "Proposal not found")
        return {
            "id": proposal.id,
            "summary": proposal.summary,
            "expires_at": proposal.expires_at,
            "risk": proposal.risk,
            "data_class": proposal.data_class,
            "status": (
                "rejected" if proposal.rejected_at
                else "consumed" if proposal.consumed_at
                else "approved" if proposal.approved_at
                else "pending"
            ),
        }
    finally:
        store.close()


@app.post("/proposals/{proposal_id}/approve", dependencies=LOCAL_ONLY)
def approve_proposal(proposal_id: str, request: ProposalApproveRequest):
    store = task_store()
    guardian = GuardianV2(store, Policy(workspace()))
    try:
        proposal = guardian.approve(
            proposal_id, confirm_destructive=request.confirm_destructive
        )
        return {"id": proposal.id, "status": "approved", "expires_at": proposal.expires_at}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        store.close()


@app.post("/proposals/{proposal_id}/reject", dependencies=LOCAL_ONLY)
def reject_proposal(proposal_id: str):
    store = task_store()
    guardian = GuardianV2(store, Policy(workspace()))
    try:
        proposal = guardian.reject(proposal_id)
        return {"id": proposal.id, "status": "rejected"}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        store.close()


@app.post("/proposals/{proposal_id}/execute_research", dependencies=LOCAL_ONLY)
def execute_research_proposal(proposal_id: str):
    store = task_store()
    guardian = GuardianV2(
        store,
        Policy(workspace()),
        workspace_resolver=lambda _workspace_id: workspace(),
    )
    try:
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise HTTPException(404, "Proposal not found")
        token = guardian.consume(
            proposal_id,
            proposal.args,
            proposal.workspace_id or "default",
            FETCH_USER_URL_SPEC,
        )
        registry = ToolRegistry(Policy(workspace()))
        registry.register_typed(
            FETCH_USER_URL_SPEC,
            lambda url: fetch_and_store(url, workspace()),
        )
        source = registry.execute_authorized(
            "fetch_user_url",
            proposal.args,
            token,
            proposal.workspace_id or "default",
        )
        return {"status": "executed", "source": source}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        store.close()


# ---------------------------------------------------------
# STUDIO
# ---------------------------------------------------------

@app.post("/studio/read", dependencies=LOCAL_ONLY)
def studio_read(request: studio.ReadRequest):
    try:
        return studio.read_pdf(
            Policy(workspace()),
            request.filename,
        )

    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc

    except studio.StudioError as exc:
        raise HTTPException(422, str(exc)) from exc

    except OSError as exc:
        raise HTTPException(
            400,
            "Could not read workspace PDF",
        ) from exc


@app.post("/studio/create", dependencies=LOCAL_ONLY)
def studio_create(request: studio.CreateRequest):
    try:
        return studio.create_document(
            Policy(workspace()),
            request,
        )

    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc

    except (studio.StudioError, ResearchError) as exc:
        raise HTTPException(422, str(exc)) from exc

    except OSError as exc:
        raise HTTPException(
            400,
            "Could not create a workspace document",
        ) from exc