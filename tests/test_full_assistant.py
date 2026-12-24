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
