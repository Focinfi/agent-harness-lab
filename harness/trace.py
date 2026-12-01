"""Structured execution trace (JSONL) and a small summary view.

A trace is how an agent failure becomes debuggable. Each span records what
happened, how long it took, and what it cost. The format is intentionally close
to OpenTelemetry's span model so it can be exported later without a rewrite.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .types import now_iso


class Tracer:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, kind: str, run_id: str, step: int = 0, **fields: Any) -> dict[str, Any]:
        record = {"ts": now_iso(), "run_id": run_id, "step": step, "kind": kind, **fields}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record

    def read(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        records = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if run_id is None or record.get("run_id") == run_id:
                    records.append(record)
        return records

    def summary(self, run_id: str) -> dict[str, Any]:
        records = self.read(run_id)
        kinds = Counter(r.get("kind") for r in records)
        tools = Counter(r.get("tool") for r in records if r.get("kind") == "tool")
        failures = Counter(
            r.get("error_code", "")
            for r in records
            if r.get("kind") == "tool" and not r.get("ok", False)
        )
        llm = [r for r in records if r.get("kind") == "llm"]
        return {
            "run_id": run_id,
            "events": len(records),
            "steps": max((r.get("step", 0) for r in records), default=0),
            "llm_calls": kinds.get("llm", 0),
            "tool_calls": kinds.get("tool", 0),
            "policy_denials": kinds.get("deny", 0),
            "compactions": kinds.get("compact", 0),
            "tokens_in": sum(int(r.get("tokens_in", 0) or 0) for r in llm),
            "tokens_out": sum(int(r.get("tokens_out", 0) or 0) for r in llm),
            "cache_hit_tokens": sum(int(r.get("cache_hit_tokens", 0) or 0) for r in llm),
            "cache_miss_tokens": sum(int(r.get("cache_miss_tokens", 0) or 0) for r in llm),
            "cost_usd": round(sum(float(r.get("cost_usd", 0) or 0) for r in llm), 6),
            "llm_ms": sum(int(r.get("duration_ms", 0) or 0) for r in llm),
            "tools": dict(tools),
            "failures": {k: v for k, v in failures.items() if k},
        }
