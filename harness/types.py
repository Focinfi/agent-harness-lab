"""Core data types shared by the harness."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "arguments": self.arguments,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolCall":
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            arguments=dict(data.get("arguments") or {}),
            raw_arguments=str(data.get("raw_arguments", "")),
        )


@dataclass
class LLMResponse:
    final: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    reasoning: str = ""
    finish_reason: str = ""
    raw: dict[str, Any] | None = None


@dataclass
class ToolResult:
    call_id: str
    name: str
    ok: bool
    content: str
    error_code: str = ""
    duration_ms: int = 0
    truncated: bool = False

    def to_message(self) -> dict[str, Any]:
        return {
            "role": "tool",
            "tool_call_id": self.call_id,
            "name": self.name,
            "content": self.content,
            "ok": self.ok,
            "error_code": self.error_code,
        }


@dataclass
class Decision:
    """Policy decision for a single tool call."""

    level: str  # "allow" | "approval" | "deny"
    reason: str = ""


@dataclass
class RunState:
    run_id: str
    task: str
    status: str  # running | done | max_steps | budget_exceeded
    step: int
    messages: list[dict[str, Any]]
    workspace: str
    model: str
    final: str | None = None
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "task": self.task,
            "status": self.status,
            "step": self.step,
            "messages": self.messages,
            "workspace": self.workspace,
            "model": self.model,
            "final": self.final,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "meta": self.meta,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunState":
        return cls(
            run_id=data["run_id"],
            task=data["task"],
            status=data["status"],
            step=int(data["step"]),
            messages=list(data.get("messages") or []),
            workspace=data["workspace"],
            model=data.get("model", "unknown"),
            final=data.get("final"),
            created_at=data.get("created_at", now_iso()),
            updated_at=data.get("updated_at", now_iso()),
            meta=dict(data.get("meta") or {}),
        )


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
