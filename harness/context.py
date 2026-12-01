"""Context assembly and compaction.

The model does not see the database, the trace, or the filesystem. It only sees
what we put into this list. So context building is a first-class engineering
problem, not string concatenation:

* keep a stable system prompt and the original task, always;
* keep the most recent complete turns verbatim;
* turn older turns into a compact, structured summary;
* truncate tool output before it enters the window;
* never split an assistant tool-call message from its tool results.

Tokens are estimated with a cheap heuristic (CJK characters count as ~1 token,
other characters as ~0.25). It is intentionally conservative and dependency-free;
swap in a real tokenizer when the model provider exposes one.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

TOOL_RESULT_CHARS = 1200
OLD_TOOL_RESULT_CHARS = 400
SUMMARY_ITEM_CHARS = 220


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if ord(ch) > 0x2E7F)
    other = len(text) - cjk
    return int(cjk + other / 4) + 1


def _message_tokens(message: dict[str, Any]) -> int:
    total = 4
    total += estimate_tokens(str(message.get("content", "")))
    for call in message.get("tool_calls") or []:
        total += estimate_tokens(str(call.get("name", "")))
        total += estimate_tokens(json.dumps(call.get("arguments", {}), ensure_ascii=False))
        total += 8
    return total


@dataclass
class ContextStats:
    before_tokens: int = 0
    after_tokens: int = 0
    total_messages: int = 0
    kept_messages: int = 0
    dropped_turns: int = 0
    truncated_results: int = 0
    compacted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "before_tokens": self.before_tokens,
            "after_tokens": self.after_tokens,
            "total_messages": self.total_messages,
            "kept_messages": self.kept_messages,
            "dropped_turns": self.dropped_turns,
            "truncated_results": self.truncated_results,
            "compacted": self.compacted,
        }


@dataclass
class BuildResult:
    messages: list[dict[str, Any]]
    stats: ContextStats


class ContextBuilder:
    def __init__(
        self,
        system_prompt: str,
        budget_tokens: int = 12_000,
        keep_last_turns: int = 6,
        tool_result_chars: int = TOOL_RESULT_CHARS,
        summarizer: Callable[[list[dict[str, Any]]], str] | None = None,
    ) -> None:
        self.system_prompt = system_prompt.strip()
        self.budget_tokens = budget_tokens
        self.keep_last_turns = max(1, keep_last_turns)
        self.tool_result_chars = tool_result_chars
        self.summarizer = summarizer or self._default_summary

    # -- public ----------------------------------------------------------- #
    def build(self, task: str, history: list[dict[str, Any]]) -> BuildResult:
        stats = ContextStats(
            before_tokens=estimate_tokens(self.system_prompt)
            + estimate_tokens(task)
            + sum(_message_tokens(m) for m in history),
            total_messages=len(history),
        )

        turns = self._group_turns(history)
        kept = [
            [dict(message) for message in turn]
            for turn in turns[-self.keep_last_turns :]
        ]
        dropped = turns[: -self.keep_last_turns] if len(turns) > self.keep_last_turns else []

        summary = ""
        if dropped:
            stats.dropped_turns = len(dropped)
            summary = self.summarizer([m for turn in dropped for m in turn])

        # Truncate tool results in the kept window before spending budget on them.
        kept_flat = [m for turn in kept for m in turn]
        for message in kept_flat:
            if message.get("role") == "tool":
                content = str(message.get("content", ""))
                if len(content) > self.tool_result_chars:
                    message["content"] = (
                        content[: self.tool_result_chars - 180]
                        + "\n...[older tool output truncated]...\n"
                        + content[-120:]
                    )
                    stats.truncated_results += 1

        system = {"role": "system", "content": self.system_prompt}
        user = {"role": "user", "content": task}
        summary_msg = (
            {"role": "system", "content": "Earlier steps, compacted:\n" + summary}
            if summary
            else None
        )

        fixed_tokens = _message_tokens(system) + _message_tokens(user)
        if summary_msg:
            fixed_tokens += _message_tokens(summary_msg)

        # Add turns newest-first until the budget is exhausted, then restore order.
        selected: list[list[dict[str, Any]]] = []
        used = fixed_tokens
        for turn in reversed(kept):
            turn_tokens = sum(_message_tokens(m) for m in turn)
            if selected and used + turn_tokens > self.budget_tokens:
                stats.dropped_turns += 1
                dropped.append(turn)
                continue
            selected.append(turn)
            used += turn_tokens
        selected.reverse()

        messages = [system, user]
        if summary_msg:
            messages.append(summary_msg)
        for turn in selected:
            messages.extend(turn)

        stats.kept_messages = sum(len(t) for t in selected)
        stats.after_tokens = sum(_message_tokens(m) for m in messages)
        stats.compacted = bool(summary) or stats.truncated_results > 0 or bool(dropped)
        return BuildResult(messages=messages, stats=stats)

    # -- internals -------------------------------------------------------- #
    @staticmethod
    def _group_turns(history: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        turns: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        for message in history:
            role = message.get("role")
            if role == "assistant":
                if current:
                    turns.append(current)
                current = [message]
            elif current:
                current.append(message)
            else:
                turns.append([message])
        if current:
            turns.append(current)
        return turns

    @staticmethod
    def _default_summary(messages: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for message in messages:
            role = message.get("role")
            if role == "assistant":
                calls = message.get("tool_calls") or []
                if calls:
                    names = ", ".join(str(c.get("name")) for c in calls)
                    lines.append(f"- assistant planned: {names}")
                elif message.get("content"):
                    lines.append(f"- assistant said: {str(message['content'])[:SUMMARY_ITEM_CHARS]}")
            elif role == "tool":
                status = "ok" if message.get("ok", True) else f"failed ({message.get('error_code', '')})"
                text = str(message.get("content", "")).replace("\n", " ")[:SUMMARY_ITEM_CHARS]
                lines.append(f"- {message.get('name', 'tool')} -> {status}: {text}")
        if not lines:
            return "(no earlier steps)"
        return "\n".join(lines[-40:])
