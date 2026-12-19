"""AEGIS local-only development API. Do not expose publicly."""

import os
import re
import json
import hashlib
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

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
from .tasks.engine import TaskEngine
from .workspaces import list_workspaces, resolve_workspace
from .workflows.project_health import (
    REPORT_WRITE_SPEC,
    start_project_health,
    write_project_health_report,
)
from .appdata import get_app_data_dir
from .verify import verify_file_exists, verify_file_sha256
from .gateway.config import load_config
from .gateway.router import provider_from_config
from datetime import datetime
from .doc_index import DocumentIndex
from .multi_research import multi_report
from .workflows.documents_report import start_documents_report
from .coding.workflow import WORKSPACE_APPLY_PATCH_SPEC, start_coding_patch
from .coding.workspace_patch import apply_workspace_patch
from .coding.workspace_patch import git_checkpoint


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
    if os.getenv("AEGIS_TASKS_DB"):
        return TaskStore(Path(os.getenv("AEGIS_TASKS_DB")))
    from .appdata import get_app_data_dir
    return TaskStore(get_app_data_dir() / "tasks.sqlite3")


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


@app.get("/workspaces", dependencies=LOCAL_ONLY)
def api_list_workspaces():
    return {"workspaces": list_workspaces()}


class DocumentIndexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str = Field(min_length=1, max_length=64)


@app.post("/documents/index", dependencies=LOCAL_ONLY)
def documents_index(request: DocumentIndexRequest):
    try:
        root = resolve_workspace(request.workspace_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc
    index = DocumentIndex(request.workspace_id)
    try:
        return index.index_workspace(root)
    finally:
        index.close()


class MultiResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str = Field(min_length=1, max_length=64)
    urls: list[str] = Field(min_length=1, max_length=5)
    quote: str | None = Field(default=None, max_length=1500)
    question: str | None = Field(default=None, max_length=600)
    model_summary: StrictBool = False


@app.post("/research/multi_report", dependencies=LOCAL_ONLY)
def research_multi_report(request: MultiResearchRequest):
    try:
        resolve_workspace(request.workspace_id)
        manifest = multi_report(request.workspace_id, request.urls, request.quote,
                                request.model_summary)
        store = task_store()
        guardian = GuardianV2(store, Policy(workspace()),
                              workspace_resolver=lambda _id: resolve_workspace(request.workspace_id))
        try:
            task = store.create_task("research_multi_report", request.workspace_id,
                                     {"urls": request.urls})
            engine = TaskEngine(store)
            for i, (step_id, tool) in enumerate((
                ("fetch_sources", "research.multi"),
                ("write_report", "report.write"),
            ), 0):
                engine.add_step(task.id, step_id, i, tool, "1", {},
                                "read" if step_id == "fetch_sources" else "write", "public")
            engine.start_task(task.id)
            engine.mark_step_running(task.id, "fetch_sources")
            engine.complete_step(task.id, "fetch_sources", "executed",
                                 verification={"source_count": len(manifest["sources"])})
            engine.complete_step(task.id, "fetch_sources", "verified")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            txt = "AEGIS Multi-Source Research Report\n"
            txt += "\n".join(json.dumps(source, sort_keys=True) for source in manifest["sources"])
            js = json.dumps(manifest, sort_keys=True, indent=2)
            args = {
                "workspace_id": request.workspace_id, "task_id": task.id,
                "filename_txt": f"health-{stamp}.txt",
                "filename_json": f"health-{stamp}.json",
                "txt_sha256": __import__("hashlib").sha256(txt.encode()).hexdigest(),
                "json_sha256": __import__("hashlib").sha256(js.encode()).hexdigest(),
                "txt_bytes": len(txt.encode()), "json_bytes": len(js.encode()),
            }
            proposal = guardian.propose(task.id, "write_report", request.workspace_id,
                                        REPORT_WRITE_SPEC, args)
            staging = get_app_data_dir() / "staging" / request.workspace_id / task.id
            staging.mkdir(parents=True, exist_ok=True)
            (staging / args["filename_txt"]).write_bytes(txt.encode())
            (staging / args["filename_json"]).write_bytes(js.encode())
            store.transition_task(task.id, "awaiting_approval")
            return {"status": "awaiting_approval", "task_id": task.id,
                    "manifest": manifest,
                    "proposal": {"proposal_id": proposal.id,
                                 "summary": proposal.summary,
                                 "expires_at": proposal.expires_at,
                                 "action_hash": proposal.action_hash}}
        finally:
            store.close()
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/documents", dependencies=LOCAL_ONLY)
def documents_list(workspace_id: str):
    try:
        root = resolve_workspace(workspace_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc
    index = DocumentIndex(workspace_id)
    try:
        rows = index.connection.execute(
            "SELECT id,path,kind,size_bytes,pages,chars,sha256,indexed_at,status,warnings "
            "FROM documents ORDER BY path LIMIT 500"
        ).fetchall()
        return {"documents": [dict(row) for row in rows]}
    finally:
        index.close()


@app.get("/documents/search", dependencies=LOCAL_ONLY)
def documents_search(workspace_id: str, q: str = "", limit: int = 20):
    try:
        resolve_workspace(workspace_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc
    index = DocumentIndex(workspace_id)
    try:
        root = resolve_workspace(workspace_id)
        return {"status": index.status(root), "results": index.search(q, limit)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        index.close()


@app.get("/providers", dependencies=LOCAL_ONLY)
def api_providers():
    store = task_store()
    try:
        config = load_config()
        providers = []
        for spec in config.providers:
            provider = provider_from_config(spec)
            usage, cost = store.get_provider_usage(provider.id)
            import os
            providers.append({
                "id": provider.id,
                "kind": provider.kind,
                "model": provider.model,
                "allowed_data_classes": list(provider.allowed_data_classes),
                "paid": provider.paid,
                "daily_request_limit": provider.daily_request_limit,
                "available": provider.available(),
                "usage_today": {"requests": usage, "est_cost_usd": cost},
                "has_key": bool(spec.api_key_env and os.getenv(spec.api_key_env)),
            })
        return {"providers": providers}
    finally:
        store.close()


@app.get("/consents", dependencies=LOCAL_ONLY)
def api_consents():
    store = task_store()
    try:
        return {"consents": store.list_consents()}
    finally:
        store.close()


class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1, max_length=128)
    data_class: Literal["public", "project", "personal"]
    granted: StrictBool
    terms_reviewed_at: str = Field(min_length=1)
    terms_version: str | None = None


@app.post("/consents", dependencies=LOCAL_ONLY)
def api_record_consent(request: ConsentRequest):
    config = load_config()
    if request.provider_id not in {p.id for p in config.providers}:
        raise HTTPException(404, "Provider not found")
    try:
        datetime.fromisoformat(request.terms_reviewed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "terms_reviewed_at must be an ISO timestamp") from exc
    store = task_store()
    try:
        row = store.record_consent(
            request.provider_id,
            request.data_class,
            request.granted,
            request.terms_reviewed_at,
            request.terms_version,
        )
        return row
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        store.close()


class TaskCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["project_health", "documents_report", "coding_analysis", "coding_patch"]
    workspace_id: str = Field(max_length=64)
    inputs: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_inputs(self):
        allowed = {"project_health": {"model_summary"},
                   "documents_report": {"question","query","document_ids","paths","model_summary"},
                   "coding_analysis": {"prompt","query","stacktrace","use_model","path"},
                   "coding_patch": {"reason","prompt","path","new_content","expected_old_sha256"}}
        if set(self.inputs) - allowed.get(self.kind, set()):
            raise ValueError("unsupported task inputs")
        if "model_summary" in self.inputs and type(self.inputs["model_summary"]) is not bool:
            raise ValueError("model_summary must be boolean")
        return self


@app.post("/tasks", dependencies=LOCAL_ONLY)
def create_task(request: TaskCreateRequest):
    try:
        root = resolve_workspace(request.workspace_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    store = task_store()
    guardian = GuardianV2(
        store,
        Policy(workspace()),
        workspace_resolver=lambda _id: root,
    )
    try:
        if request.kind == "coding_patch":
            required = {"path", "new_content", "expected_old_sha256"}
            if not required.issubset(request.inputs):
                raise HTTPException(422, "coding_patch requires path/new_content/expected_old_sha256")
            result = start_coding_patch(
                TaskEngine(store), store, guardian, request.workspace_id, root,
                request.inputs["path"], request.inputs["new_content"],
                request.inputs.get("reason", ""),
            )
            task = result["task"]
            proposal = result["proposal"]
            return {
                "task_id": task.id, "status": task.status,
                "proposal": {"proposal_id": proposal.id,
                             "summary": proposal.summary,
                             "expires_at": proposal.expires_at,
                             "action_hash": proposal.action_hash},
                "patch": result["patch"],
            }
        if request.kind == "coding_analysis":
            if "use_model" in request.inputs and type(request.inputs["use_model"]) is not bool:
                raise HTTPException(422, "use_model must be boolean")
            from aegis.coding.analysis import analyze_workspace
            findings = analyze_workspace(
                root,
                request.inputs.get("prompt") or request.inputs.get("query") or "",
                request.inputs.get("path"),
                request.inputs.get("stacktrace"),
            )
            model_note = "Model summary: not requested"
            if request.inputs.get("use_model", False):
                model_note = "Model summary unavailable: model integration pending"
            task = store.create_task("coding_analysis", request.workspace_id,
                                     {"prompt": request.inputs.get("prompt") or request.inputs.get("query") or "",
                                      "use_model": request.inputs.get("use_model", False)})
            engine = TaskEngine(store)
            engine.add_step(task.id, "static_analysis", 0, "coding.analyze", "1",
                            {}, "read", "project")
            engine.start_task(task.id)
            engine.mark_step_running(task.id, "static_analysis")
            engine.complete_step(task.id, "static_analysis", "executed",
                                 verification={"request_hash": findings["request_hash"]})
            engine.complete_step(task.id, "static_analysis", "verified",
                                 verification={"request_hash": findings["request_hash"]})
            engine.store.transition_task(task.id, "completed",
                                         result={"findings": findings, "model_summary": model_note})
            return {"task_id": task.id, "status": "completed",
                    "findings": findings, "model_summary": model_note}
        if request.kind == "project_health":
            result = start_project_health(
                TaskEngine(store), store, guardian, request.workspace_id, root,
                model_summary=request.inputs.get("model_summary", False),
            )
        else:
            question = request.inputs.get("question") or request.inputs.get("query")
            if not isinstance(question, str) or not 1 <= len(question) <= 600:
                raise HTTPException(422, "question/query is required")
            paths = request.inputs.get("paths")
            if paths is not None and not isinstance(paths, list):
                raise HTTPException(422, "paths must be a list")
            result = start_documents_report(
                TaskEngine(store), store, guardian, request.workspace_id, root,
                question, paths, request.inputs.get("model_summary", False),
            )
        task = result["task"]
        proposal = result["proposal"]
        return {
            "task_id": task.id,
            "status": task.status,
            "proposal": {
                "proposal_id": proposal.id,
                "summary": proposal.summary,
                "expires_at": proposal.expires_at,
                "action_hash": proposal.action_hash,
            },
            "read_findings_summary": result["read_findings_summary"],
        }
    finally:
        store.close()


@app.get("/tasks", dependencies=LOCAL_ONLY)
def list_tasks():
    store = task_store()
    try:
        return {"tasks": [
            {
                "id": task.id,
                "kind": task.kind,
                "status": task.status,
                "workspace_id": task.workspace_id,
                "created_at": task.created_at,
                "updated_at": task.updated_at,
            }
            for task in store.list_tasks()
        ]}
    finally:
        store.close()


@app.get("/tasks/{task_id}", dependencies=LOCAL_ONLY)
def task_details(task_id: str):
    store = task_store()
    try:
        task = store.get_task(task_id)
        if task is None:
            raise HTTPException(404, "Task not found")
        steps = [
            {
                "step_id": step.step_id,
                "tool_name": step.tool_name,
                "status": step.status,
                "risk": step.risk,
                "data_class": step.data_class,
                "verification": step.verification,
                "result_summary": step.result_summary,
            }
            for step in store.get_steps(task_id)
        ]
        proposals = [
            {
                "id": p.id,
                "summary": p.summary,
                "expires_at": p.expires_at,
                "risk": p.risk,
                "data_class": p.data_class,
            }
            for p in store.list_proposals(task_id)
        ]
        return {"task": task, "steps": steps, "proposals": proposals}
    finally:
        store.close()


@app.post("/tasks/{task_id}/cancel", dependencies=LOCAL_ONLY)
def cancel_task(task_id: str):
    store = task_store()
    try:
        task = TaskEngine(store).cancel_task(task_id)
        return {"task_id": task.id, "status": task.status}
    finally:
        store.close()


@app.post("/proposals/{proposal_id}/execute", dependencies=LOCAL_ONLY)
def execute_proposal(proposal_id: str):
    store = task_store()
    engine = TaskEngine(store)
    try:
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise HTTPException(404, "Proposal not found")
        if proposal.tool_name == "fetch_user_url":
            return execute_research_proposal(proposal_id)

        task = store.get_task(proposal.task_id)
        if task is None:
            raise HTTPException(404, "Task not found")
        if task.status != "awaiting_approval":
            raise HTTPException(409, f"Task is not awaiting approval: {task.status}")

        if proposal.tool_name == "workspace.apply_patch":
            engine.store.transition_task(proposal.task_id, "running")
            engine.mark_step_running(proposal.task_id, "apply_patch")
            guardian = GuardianV2(
                store,
                Policy(workspace()),
                workspace_resolver=lambda _id: resolve_workspace(proposal.workspace_id),
            )
            try:
                token = guardian.consume(
                    proposal_id,
                    proposal.args,
                    proposal.workspace_id or "default",
                    WORKSPACE_APPLY_PATCH_SPEC,
                )
                root = resolve_workspace(proposal.workspace_id)
                before = git_checkpoint(root)
                result = apply_workspace_patch(
                    root,
                    proposal.args["path"],
                    proposal.args["expected_old_sha256"],
                    proposal.args["new_content"],
                    proposal.args["new_sha256"],
                )
                after = git_checkpoint(root)
                engine.complete_step(proposal.task_id, "apply_patch", "executed", verification=result)
                engine.complete_step(proposal.task_id, "apply_patch", "verified", verification=result)
                engine.store.transition_task(proposal.task_id, "verifying")
                engine.store.transition_task(
                    proposal.task_id,
                    "completed",
                    result={
                        "run_receipt": {
                            "workflow": "coding_patch",
                            "path": result["path"],
                            "sha256": result["new_sha256"],
                            "git_checkpoint": {"before": before, "after": after},
                        }
                    },
                )
                return {
                    "status": "executed",
                    "result": result,
                    "git_checkpoint": {"before": before, "after": after},
                }
            except Exception as exc:
                try:
                    engine.complete_step(
                        proposal.task_id,
                        "apply_patch",
                        "failed",
                        verification={"error": str(exc)[:200]},
                    )
                except Exception:
                    pass
                try:
                    if store.get_task(proposal.task_id).status == "running":
                        engine.store.transition_task(
                            proposal.task_id,
                            "failed",
                            error_class=type(exc).__name__,
                            error_summary=str(exc)[:200],
                        )
                except Exception:
                    pass
                raise

        if proposal.tool_name != "report.write":
            raise HTTPException(409, "Unknown typed proposal")

        staging = get_app_data_dir() / "staging" / (proposal.workspace_id or "default") / proposal.task_id
        txt_path_stage = staging / proposal.args["filename_txt"]
        json_path_stage = staging / proposal.args["filename_json"]
        if not txt_path_stage.is_file() or not json_path_stage.is_file():
            raise HTTPException(409, "Report staging unavailable")
        txt = txt_path_stage.read_bytes().decode("utf-8")
        js = json_path_stage.read_bytes().decode("utf-8")

        engine.store.transition_task(proposal.task_id, "running")
        engine.mark_step_running(proposal.task_id, "write_report")
        guardian = GuardianV2(
            store,
            Policy(workspace()),
            workspace_resolver=lambda _id: resolve_workspace(proposal.workspace_id),
        )
        try:
            token = guardian.consume(
                proposal_id,
                proposal.args,
                proposal.workspace_id or "default",
                REPORT_WRITE_SPEC,
            )
            registry = ToolRegistry(Policy(workspace()))
            registry.register_typed(
                REPORT_WRITE_SPEC,
                lambda **args: write_project_health_report(
                    txt_content=txt, json_content=js, **args
                ),
            )
            written = registry.execute_authorized(
                "report.write",
                proposal.args,
                token,
                proposal.workspace_id or "default",
            )
            txt_path = Path(written["txt_path"])
            json_path = Path(written["json_path"])
            if not verify_file_exists(txt_path).verified or not verify_file_sha256(txt_path, written["txt_sha256"]).verified:
                engine.complete_step(
                    proposal.task_id,
                    "write_report",
                    "failed",
                    verification={"reason": "text_verification_failed"},
                )
                engine.store.transition_task(proposal.task_id, "verifying")
                engine.store.transition_task(
                    proposal.task_id,
                    "failed",
                    error_class="VerificationError",
                    error_summary="Text report verification failed",
                )
                raise HTTPException(500, "Text report verification failed")
            if not verify_file_exists(json_path).verified or not verify_file_sha256(json_path, written["json_sha256"]).verified:
                engine.complete_step(
                    proposal.task_id,
                    "write_report",
                    "failed",
                    verification={"reason": "json_verification_failed"},
                )
                engine.store.transition_task(proposal.task_id, "verifying")
                engine.store.transition_task(
                    proposal.task_id,
                    "failed",
                    error_class="VerificationError",
                    error_summary="JSON report verification failed",
                )
                raise HTTPException(500, "JSON report verification failed")

            engine.complete_step(
                proposal.task_id,
                "write_report",
                "executed",
                verification={
                    "txt_sha256": written["txt_sha256"],
                    "json_sha256": written["json_sha256"],
                },
            )
            engine.complete_step(
                proposal.task_id,
                "write_report",
                "verified",
                verification={
                    "txt_sha256": written["txt_sha256"],
                    "json_sha256": written["json_sha256"],
                },
            )
            task = store.get_task(proposal.task_id)
            workflow = task.kind if task else "project_health"
            engine.store.transition_task(proposal.task_id, "verifying")
            engine.store.transition_task(
                proposal.task_id,
                "completed",
                result={
                    "run_receipt": {
                        "workflow": workflow,
                        "model": None,
                        "providers": [],
                        "approvals": 1,
                    }
                },
            )
            return {"status": "executed", "files": written}
        except Exception as exc:
            try:
                engine.complete_step(
                    proposal.task_id,
                    "write_report",
                    "failed",
                    verification={"error": str(exc)[:200]},
                )
            except Exception:
                pass
            try:
                current = store.get_task(proposal.task_id)
                if current and current.status == "running":
                    engine.store.transition_task(
                        proposal.task_id,
                        "failed",
                        error_class=type(exc).__name__,
                        error_summary=str(exc)[:200],
                    )
            except Exception:
                pass
            raise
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