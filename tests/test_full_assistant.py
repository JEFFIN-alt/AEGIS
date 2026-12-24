import os
from aegis.brain import chat_intent
from aegis.gateway.config import load_config
from aegis.memory import append_memory, read_memory

def test_remember_intent():
    r = chat_intent("remember I like Malayalam replies")
    assert r["kind"] == "proposal" and r["proposal"]["type"] == "memory_remember"

def test_project_health_intent():
    r = chat_intent("check my project health")
    assert r["proposal"]["type"] == "project_health"

def test_no_intent():
    assert chat_intent("hello") is None

def test_memory_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_MEMORY_FILE", str(tmp_path / "memory.md"))
    append_memory("Jeffin likes Manglish")
    assert "Manglish" in read_memory()

def test_openrouter_env_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AEGIS_PROVIDERS_FILE", str(tmp_path / "none.toml"))
    cfg = load_config()
    p = [x for x in cfg.providers if x.id == "openrouter-free"]
    assert p and p[0].paid is False and p[0].model == "openrouter/free"
    assert p[0].daily_request_limit == 50

def test_no_key_no_env_provider(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("AEGIS_API_KEY", raising=False)
    monkeypatch.setenv("AEGIS_PROVIDERS_FILE", str(tmp_path / "none.toml"))
    assert load_config().providers == ()

def test_chat_project_health_fresh_no_workspace(tmp_path, monkeypatch):
    """Fresh UI, no workspace configured: Approve must work, not 409."""
    monkeypatch.setenv("AEGIS_WORKSPACES_FILE", str(tmp_path / "workspaces.toml"))
    monkeypatch.setenv("AEGIS_TASKS_DB", str(tmp_path / "tasks.sqlite3"))
    monkeypatch.setenv("AEGIS_DATA_DIR", str(tmp_path / "data"))
    from aegis.api import ChatProjectHealthRequest, chat_project_health
    from aegis.workspaces import list_workspaces
    assert list_workspaces() == []
    result = chat_project_health(ChatProjectHealthRequest())
    assert result["workspace_id"] == "aegis"
    assert result["proposal"]["proposal_id"]
    assert "AEGIS folder itself" in result["message"]
    assert [w["id"] for w in list_workspaces()] == ["aegis"]
    # Second approve while first awaits decision: clear actionable 409,
    # not a crash or a generic "conflicts with task state".
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as excinfo:
        chat_project_health(ChatProjectHealthRequest())
    assert excinfo.value.status_code == 409
    assert "Tasks & Approvals" in excinfo.value.detail

def test_ui_shows_server_detail_before_generic():
    from pathlib import Path
    ui = (Path(__file__).parents[1] / "aegis" / "ui.js").read_text(encoding="utf-8")
    assert "detail || API_MESSAGES[response.status]" in ui
