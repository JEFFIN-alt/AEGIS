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
    proposal_columns = _columns(connection, "proposals")
    if "workspace_id" not in proposal_columns:
        connection.execute("ALTER TABLE proposals ADD COLUMN workspace_id TEXT")
    if "args_json" not in proposal_columns:
        connection.execute("ALTER TABLE proposals ADD COLUMN args_json TEXT")
    intent_columns = _columns(connection, "step_intents")
    if "proposal_id" not in intent_columns:
        connection.execute("ALTER TABLE step_intents ADD COLUMN proposal_id TEXT")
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
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_proposals_task "
        "ON proposals(task_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_proposals_status "
        "ON proposals(approved_at,consumed_at,rejected_at,expires_at)"
    )
    connection.execute("PRAGMA user_version = 3")
