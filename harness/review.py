"""Human review queue for escalated cases.

An agent that escalates everything is useless if nobody can review the queue.
This module makes the human step explicit and measurable:

    pending -> approved / rejected / modified

Every decision records who, when, and why. Metrics answer the questions a
business owner actually asks: how many cases wait, how often the agent is
overruled, and how long a human spends per case.
"""
from __future__ import annotations

import json
import random
import sqlite3
import string
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_items (
    id           TEXT PRIMARY KEY,
    alert_id     TEXT NOT NULL,
    decision     TEXT NOT NULL,
    severity     TEXT NOT NULL,
    case_json    TEXT NOT NULL,
    run_id       TEXT NOT NULL,
    status       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    reviewer     TEXT,
    note         TEXT,
    pending_path TEXT NOT NULL,
    final_path   TEXT NOT NULL,
    cost_usd     REAL NOT NULL DEFAULT 0,
    steps        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_review_status ON review_items(status, created_at);
"""

ACTIONS = {"approve": "approved", "reject": "rejected", "modify": "modified"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def new_id() -> str:
    stamp = _now().strftime("%Y%m%d-%H%M%S")
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f"case-{stamp}-{suffix}"


@dataclass
class ReviewItem:
    id: str
    alert_id: str
    decision: str
    severity: str
    case: dict[str, Any]
    run_id: str
    status: str
    created_at: str
    pending_path: str
    final_path: str
    cost_usd: float = 0.0
    steps: int = 0
    decided_at: str | None = None
    reviewer: str | None = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = self.__dict__.copy()
        return payload


class ReviewQueue:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # -- write ------------------------------------------------------------ #
    def enqueue(
        self,
        case: dict[str, Any],
        run_id: str,
        pending_path: Path,
        final_path: Path,
        cost_usd: float = 0.0,
        steps: int = 0,
    ) -> str:
        item_id = new_id()
        self._conn.execute(
            """
            INSERT INTO review_items
            (id, alert_id, decision, severity, case_json, run_id, status,
             created_at, pending_path, final_path, cost_usd, steps)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                case.get("alert_id", ""),
                case.get("decision", ""),
                case.get("severity", ""),
                json.dumps(case, ensure_ascii=False),
                run_id,
                _iso(_now()),
                str(pending_path),
                str(final_path),
                float(cost_usd),
                int(steps),
            ),
        )
        self._conn.commit()
        return item_id

    def decide(
        self,
        item_id: str,
        action: str,
        reviewer: str = "human",
        note: str = "",
    ) -> ReviewItem:
        if action not in ACTIONS:
            raise ValueError(f"action must be one of {sorted(ACTIONS)}")
        item = self.get(item_id)
        if item is None:
            raise KeyError(f"review item not found: {item_id}")
        if item.status != "pending":
            raise ValueError(f"item {item_id} is already {item.status}")

        status = ACTIONS[action]
        decided_at = _iso(_now())
        case = dict(item.case)
        case["review"] = {
            "status": status,
            "reviewer": reviewer,
            "decided_at": decided_at,
            "note": note,
        }

        pending = Path(item.pending_path)
        final = Path(item.final_path)
        if action in ("approve", "modify"):
            final.parent.mkdir(parents=True, exist_ok=True)
            final.write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if pending.exists() and pending != final:
                pending.unlink()
        elif pending.exists():
            # Keep the rejected case for audit, but mark it clearly.
            pending.write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        self._conn.execute(
            "UPDATE review_items SET status=?, decided_at=?, reviewer=?, note=?, case_json=? WHERE id=?",
            (status, decided_at, reviewer, note, json.dumps(case, ensure_ascii=False), item_id),
        )
        self._conn.commit()
        return self.get(item_id)  # type: ignore[return-value]

    # -- read ------------------------------------------------------------- #
    def get(self, item_id: str) -> ReviewItem | None:
        row = self._conn.execute("SELECT * FROM review_items WHERE id=?", (item_id,)).fetchone()
        return self._row_to_item(row) if row else None

    def list(self, status: str | None = None, limit: int = 20) -> list[ReviewItem]:
        if status:
            rows = self._conn.execute(
                "SELECT * FROM review_items WHERE status=? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM review_items ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_item(row) for row in rows]

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> ReviewItem:
        return ReviewItem(
            id=row["id"],
            alert_id=row["alert_id"],
            decision=row["decision"],
            severity=row["severity"],
            case=json.loads(row["case_json"]),
            run_id=row["run_id"],
            status=row["status"],
            created_at=row["created_at"],
            pending_path=row["pending_path"],
            final_path=row["final_path"],
            cost_usd=row["cost_usd"],
            steps=row["steps"],
            decided_at=row["decided_at"],
            reviewer=row["reviewer"],
            note=row["note"],
        )

    # -- metrics ---------------------------------------------------------- #
    def metrics(self) -> dict[str, Any]:
        rows = self._conn.execute("SELECT * FROM review_items").fetchall()
        items = [self._row_to_item(row) for row in rows]
        decided = [item for item in items if item.status != "pending"]
        latencies = []
        for item in decided:
            if item.decided_at:
                start = datetime.fromisoformat(item.created_at)
                end = datetime.fromisoformat(item.decided_at)
                latencies.append((end - start).total_seconds() / 60)
        latencies.sort()

        def median(values: list[float]) -> float:
            if not values:
                return 0.0
            mid = len(values) // 2
            if len(values) % 2:
                return round(values[mid], 2)
            return round((values[mid - 1] + values[mid]) / 2, 2)

        return {
            "total": len(items),
            "pending": sum(1 for item in items if item.status == "pending"),
            "approved": sum(1 for item in items if item.status == "approved"),
            "rejected": sum(1 for item in items if item.status == "rejected"),
            "modified": sum(1 for item in items if item.status == "modified"),
            "approval_rate": round(
                sum(1 for item in items if item.status == "approved") / len(decided), 4
            ) if decided else 0.0,
            "median_review_minutes": median(latencies),
            "avg_agent_cost_usd": round(
                sum(item.cost_usd for item in items) / len(items), 6
            ) if items else 0.0,
            "avg_steps": round(sum(item.steps for item in items) / len(items), 2) if items else 0.0,
        }


def roi(
    metrics: dict[str, Any],
    manual_minutes: float = 25.0,
    review_minutes: float = 5.0,
    hourly_rate_cny: float = 300.0,
    usd_cny: float = 7.2,
    monthly_volume: int = 1000,
) -> dict[str, Any]:
    """Simple per-case and monthly comparison against the manual process."""
    agent_cost_cny = float(metrics.get("avg_agent_cost_usd", 0.0)) * usd_cny
    manual_cost_cny = manual_minutes / 60 * hourly_rate_cny
    review_cost_cny = review_minutes / 60 * hourly_rate_cny
    net_saving_cny = round(manual_cost_cny - agent_cost_cny - review_cost_cny, 2)
    return {
        "manual_cost_cny": round(manual_cost_cny, 2),
        "agent_cost_cny": round(agent_cost_cny, 2),
        "review_cost_cny": round(review_cost_cny, 2),
        "net_saving_per_case_cny": net_saving_cny,
        "monthly_saving_cny": round(net_saving_cny * monthly_volume, 2),
        "manual_minutes": manual_minutes,
        "review_minutes": review_minutes,
        "monthly_volume": monthly_volume,
        "approval_rate": metrics.get("approval_rate", 0.0),
        "median_review_minutes": metrics.get("median_review_minutes", 0.0),
    }
