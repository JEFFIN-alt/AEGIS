"""Ordered SQLite migrations for the AEGIS Task Engine."""
from __future__ import annotations

import sqlite3


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        row[1]
        for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    }


def migrate(connection: sqlite3.Connection) -> None:
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version < 1:
        if "cancel_requested_at" not in _columns(connection, "tasks"):
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN cancel_requested_at TEXT"
            )

        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_events_task_id_id "
            "ON task_events(task_id,id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_steps_task_id_order "
            "ON task_steps(task_id,order_index)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_step_intents_task_step "
            "ON step_intents(task_id,step_id)"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_step_intents_open "
            "ON step_intents(task_id,step_id) "
            "WHERE reconciled_at IS NULL"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_step_intents_idempotency "
            "ON step_intents(task_id,step_id,idempotency_key) "
            "WHERE idempotency_key IS NOT NULL"
        )
        connection.execute("PRAGMA user_version = 1")
