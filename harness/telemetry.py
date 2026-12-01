"""Export the JSONL trace as OTLP/JSON spans.

The trace format is already span-shaped; this module maps it to the
OpenTelemetry wire format so it can be loaded into Jaeger, Tempo, or any
collector that accepts OTLP/JSON. No SDK, no protobuf, no dependency.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SPAN_KINDS = {"llm", "tool", "deny", "compact", "budget_exceeded"}


def _ns(ts: str) -> int:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1_000_000_000)


def _attr(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _span_name(record: dict[str, Any]) -> str:
    kind = record.get("kind")
    if kind == "tool":
        return f"tool {record.get('tool', 'unknown')}"
    if kind == "llm":
        return f"llm step {record.get('step', 0)}"
    if kind == "deny":
        return f"policy deny {record.get('tool', '')}".strip()
    if kind == "compact":
        return f"context compact step {record.get('step', 0)}"
    return str(kind)


def build_otlp(run_id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    run_records = [record for record in records if record.get("run_id") == run_id]
    if not run_records:
        return {"resourceSpans": []}

    trace_id = hashlib.md5(run_id.encode("utf-8")).hexdigest()
    root_id = hashlib.md5((run_id + ":root").encode("utf-8")).hexdigest()[:16]
    first = run_records[0]
    last = run_records[-1]
    start_ns = _ns(first["ts"])
    end_ns = _ns(last["ts"])

    spans: list[dict[str, Any]] = [
        {
            "traceId": trace_id,
            "spanId": root_id,
            "name": "agent run",
            "kind": 1,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(max(start_ns, end_ns)),
            "attributes": [
                _attr("run.id", run_id),
                _attr("run.status", last.get("status", "unknown")),
                _attr("run.steps", max(int(r.get("step", 0)) for r in run_records)),
            ],
            "status": {"code": 2 if last.get("status") in ("failed", "budget_exceeded") else 1},
        }
    ]

    for index, record in enumerate(run_records):
        if record.get("kind") not in SPAN_KINDS:
            continue
        duration_ms = int(record.get("duration_ms", 0) or 0)
        finish_ns = _ns(record["ts"])
        start = finish_ns - duration_ms * 1_000_000
        span_id = hashlib.md5(f"{run_id}:{index}".encode("utf-8")).hexdigest()[:16]
        attributes = [
            _attr("step", int(record.get("step", 0))),
            _attr("duration_ms", duration_ms),
        ]
        for key in ("tokens_in", "tokens_out", "cost_usd", "context_tokens", "tool", "ok",
                    "error_code", "decision", "before_tokens", "after_tokens",
                    "dropped_turns", "truncated_results", "max_cost_usd"):
            if key in record and record[key] not in (None, ""):
                attributes.append(_attr(key, record[key]))
        status_code = 2 if record.get("ok") is False else 1
        spans.append(
            {
                "traceId": trace_id,
                "spanId": span_id,
                "parentSpanId": root_id,
                "name": _span_name(record),
                "kind": 1,
                "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(finish_ns),
                "attributes": attributes,
                "status": {"code": status_code},
            }
        )

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "agent-harness-lab"}},
                        {"key": "service.version", "value": {"stringValue": "0.9.0"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "harness.trace", "version": "0.9.0"},
                        "spans": spans,
                    }
                ],
            }
        ]
    }


def export_otlp(run_id: str, records: list[dict[str, Any]], path: Path) -> dict[str, Any]:
    payload = build_otlp(run_id, records)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload
