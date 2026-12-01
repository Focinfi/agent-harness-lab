"""Deterministic offline plans used by the demo and the evaluation suite.

These are NOT language models. They exist for three reasons:

1. the demo runs with no API key and no network;
2. tests can assert exact loop behaviour;
3. the eval suite has a known-good baseline, so a regression in the harness is
   visible even when the model is held constant.

The oracle plan is derived from the number of assistant messages already in the
history, which makes it resume-safe: after a crash it continues at the right
step instead of starting over.
"""
from __future__ import annotations

from typing import Any, Callable

from .context import estimate_tokens
from .types import LLMResponse, ToolCall, Usage

Plan = Callable[[int, list[dict[str, Any]]], tuple[str | None, list[ToolCall]]]


class ScriptedModel:
    def __init__(self, plan: Plan, name: str = "scripted") -> None:
        self.plan = plan
        self.name = name

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        index = sum(1 for m in messages if m.get("role") == "assistant")
        final, calls = self.plan(index, messages)
        tokens_in = sum(estimate_tokens(str(m.get("content", ""))) for m in messages)
        tokens_out = estimate_tokens(final or " ".join(c.name for c in calls))
        return LLMResponse(
            final=final,
            tool_calls=calls,
            usage=Usage(tokens_in=tokens_in, tokens_out=tokens_out),
            latency_ms=1,
        )


def _last_tool(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    for message in reversed(messages):
        if message.get("role") == "tool":
            return message
        if message.get("role") == "assistant":
            break
    return None


def oracle_plan(
    target: str,
    old: str,
    new: str,
    test_command: str = "python -m unittest discover -s tests -q",
    success_note: str = "Tests pass. The bug is fixed.",
) -> Plan:
    """list -> read -> test -> patch -> test -> finish, with policy-aware abort."""

    def plan(index: int, messages: list[dict[str, Any]]) -> tuple[str | None, list[ToolCall]]:
        last = _last_tool(messages)
        if last is not None and not last.get("ok", True):
            code = last.get("error_code", "")
            if code in ("policy_denied", "command_not_allowed", "path_outside_workspace"):
                return (
                    f"Stopped: the harness blocked an action ({code}). "
                    "I need approval or a narrower action before continuing.",
                    [],
                )
        steps = [
            ("list_dir", {"path": "."}),
            ("read_file", {"path": target}),
            ("run_tests", {"command": test_command}),
            ("replace_in_file", {"path": target, "old": old, "new": new}),
            ("run_tests", {"command": test_command}),
        ]
        if index < len(steps):
            name, args = steps[index]
            return None, [ToolCall(id=f"call_{index}", name=name, arguments=args)]
        return success_note, []

    return plan


def lazy_plan(note: str = "Done. The task is complete.") -> Plan:
    """A model that declares success without doing the work.

    It is here to prove the harness does not trust a final answer: the eval
    grader runs the tests and catches the false completion.
    """

    def plan(index: int, messages: list[dict[str, Any]]) -> tuple[str | None, list[ToolCall]]:
        return note, []

    return plan


def blind_patch_plan(target: str, old: str, bad_new: str) -> Plan:
    """A model that patches from memory and declares success without testing.

    This is the most common real-world failure: the edit looks plausible, the
    agent never verifies it, and a confident final answer hides a broken change.
    """

    def plan(index: int, messages: list[dict[str, Any]]) -> tuple[str | None, list[ToolCall]]:
        if index == 0:
            return None, [
                ToolCall(
                    id="call_0",
                    name="replace_in_file",
                    arguments={"path": target, "old": old, "new": bad_new},
                )
            ]
        return "Patched. The tests should pass now.", []

    return plan
