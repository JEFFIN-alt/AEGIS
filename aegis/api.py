"""Lightweight API; model integration and real browsing will come later."""
import os
from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from .brain import BrainError, LlamaServerBackend, run_once
from .funding import build_registry, run_offline_demo
from .guardian import Policy

app = FastAPI(title="AEGIS", version="0.2.0-dev",
              description="Offline-safe, deterministic tool-layer prototype")
ROOT = Path(__file__).resolve().parents[1]

def workspace() -> Path:
    return Path(os.getenv("AEGIS_WORKSPACE", str(ROOT / 'workspace')))

@app.get('/health')
def health():
    return {"status": "ok", "mode": "offline_stub", "model_loaded": False}

@app.get('/tools')
def tools():
    return {"tools": build_registry(Policy(workspace())).describe()}

@app.post('/demo/funding')
def demo_funding():
    return run_offline_demo(workspace(), ROOT / 'fixtures' / 'synthetic_funders.json')


class AgentRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)

@app.get('/agent/status')
def agent_status():
    backend = LlamaServerBackend()
    try:
        model = backend.model_id()
        return {"connected": True, "model": model, "mode": "local_llama_server"}
    except BrainError:
        return {"connected": False, "model": None, "mode": "local_llama_server"}

@app.post('/agent/run')
def agent_run(request: AgentRequest):
    backend = LlamaServerBackend()
    try:
        return run_once(request.prompt, backend, workspace(),
                        ROOT / 'fixtures' / 'synthetic_funders.json')
    except BrainError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
