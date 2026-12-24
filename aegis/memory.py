"""Simple persistent memory: one markdown file, no vector DB."""
from __future__ import annotations
import os
from pathlib import Path
from .appdata import get_app_data_dir

MAX_MEMORY_BYTES = 8000

def memory_file() -> Path:
    override = os.getenv("AEGIS_MEMORY_FILE")
    return Path(override).expanduser() if override else get_app_data_dir() / "memory.md"

def read_memory(limit: int = MAX_MEMORY_BYTES) -> str:
    try:
        path = memory_file()
        if not path.is_file():
            return ""
        data = path.read_bytes()[-limit:]
        return data.decode("utf-8", errors="ignore").strip()
    except OSError:
        return ""

def append_memory(text: str) -> Path:
    text = " ".join(text.strip().split())
    if not text or len(text) > 500:
        raise ValueError("Memory text must be 1-500 characters")
    path = memory_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "" if path.is_file() else "# AEGIS Memory\n\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{header}- {text}\n")
    return path
