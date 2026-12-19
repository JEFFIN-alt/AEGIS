from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from aegis.appdata import get_app_data_dir


_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class MonitorConfig:
    id: str
    repo: str
    events: tuple[str, ...]
    enabled: bool = True


def monitors_file() -> Path:
    override = os.getenv("AEGIS_MONITORS_FILE")
    return Path(override).expanduser() if override else get_app_data_dir() / "monitors.toml"


def load_monitors(path: Path | None = None) -> list[MonitorConfig]:
    config_path = path or monitors_file()
    if not config_path.is_file():
        return []
    with config_path.open("rb") as file:
        data = tomllib.load(file)
    monitors = []
    seen = set()
    for item in data.get("monitors", []):
        monitor_id = item.get("id")
        repo = item.get("repo")
        events = item.get("events")
        if not isinstance(monitor_id, str) or not _ID_RE.fullmatch(monitor_id):
            raise ValueError("Invalid monitor id")
        if monitor_id in seen:
            raise ValueError("Duplicate monitor id")
        seen.add(monitor_id)
        if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo):
            raise ValueError("Invalid repo; expected owner/name")
        if not isinstance(events, list) or not events:
            raise ValueError("Monitor events required")
        if any(event not in {"issues", "releases"} for event in events):
            raise ValueError("Invalid monitor event")
        enabled = item.get("enabled", True)
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean")
        monitors.append(MonitorConfig(monitor_id, repo, tuple(events), enabled))
    return monitors
