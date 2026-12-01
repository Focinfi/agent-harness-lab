"""Durable run state and checkpointing.

The harness must survive a killed process. Everything needed to continue a run
lives in SQLite: the task, the message history, the current step, and the
workspace path. In-memory state is a cache, never the source of truth.
"""
from __future__ import annotations

import json
import random
import sqlite3
import string
from pathlib import Path
from typing import Any

from .types import RunState, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id     TEXT PRIMARY KEY,
    task       TEXT NOT NULL,
    status     TEXT NOT NULL,
    step       INTEGER NOT NULL DEFAULT 0,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_updated ON runs(updated_at DESC);
"""


def new_run_id() -> str:
    stamp = now_iso().replace("-", "").replace(":", "").replace("T", "-")[:15]
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f"run-{stamp}-{suffix}"


class RunStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def create(
        self,
        task: str,
        workspace: Path,
        model: str,
        meta: dict[str, Any] | None = None,
    ) -> RunState:
        state = RunState(
            run_id=new_run_id(),
            task=task,
            status="running",
            step=0,
            messages=[],
            workspace=str(workspace.resolve()),
            model=model,
            meta=dict(meta or {}),
        )
        self.save(state)
        return state

    def save(self, state: RunState) -> None:
        state.updated_at = now_iso()
        payload = json.dumps(state.to_dict(), ensure_ascii=False)
        self._conn.execute(
            """
            INSERT INTO runs (run_id, task, status, step, state_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                status=excluded.status,
                step=excluded.step,
                state_json=excluded.state_json,
                updated_at=excluded.updated_at
            """,
            (
                state.run_id,
                state.task,
                state.status,
                state.step,
                payload,
                state.created_at,
                state.updated_at,
            ),
        )
        self._conn.commit()

    def load(self, run_id: str) -> RunState:
        row = self._conn.execute("SELECT state_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"run not found: {run_id}")
        return RunState.from_dict(json.loads(row["state_json"]))

    def list(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT run_id, task, status, step, updated_at FROM runs ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete(self, run_id: str) -> None:
        self._conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
        self._conn.commit()
