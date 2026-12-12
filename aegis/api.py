"""Lightweight API; model integration and real browsing will come later."""
import os
from pathlib import Path
from fastapi import FastAPI
from .funding import build_registry, run_offline_demo
from .guardian import Policy

app = FastAPI(title="AEGIS", version="0.1.0-dev",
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
