from __future__ import annotations

import os
from pathlib import Path


def get_app_data_dir() -> Path:
    override = os.getenv("AEGIS_DATA_DIR")
    if override:
        base = Path(override).expanduser()
    elif os.name == "nt":
        local_appdata = os.getenv("LOCALAPPDATA")
        base = Path(local_appdata).expanduser() if local_appdata else Path.home() / "AppData" / "Local"
        base = base / "AEGIS"
    else:
        xdg = os.getenv("XDG_DATA_HOME")
        base = (Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share") / "aegis"
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def reports_dir(workspace_id: str, task_id: str) -> Path:
    path = get_app_data_dir() / "reports" / workspace_id / task_id
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()
