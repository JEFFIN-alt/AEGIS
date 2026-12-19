from __future__ import annotations

from aegis.gateway.config import load_config
from aegis.gateway.router import ModelRouter
from aegis.tasks.store import TaskStore
from aegis.appdata import get_app_data_dir


def get_default_router(store: TaskStore | None = None) -> ModelRouter:
    owns_store = store is None
    if store is None:
        store = TaskStore(get_app_data_dir() / "tasks.sqlite3")
    router = ModelRouter(load_config(), store)
    if owns_store:
        setattr(router, "_owned_store", store)
    return router
