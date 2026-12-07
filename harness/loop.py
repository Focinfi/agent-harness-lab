"""The agent loop.

One iteration is: build context -> ask the model -> record the assistant turn ->
execute (or refuse) each tool call -> append observations -> checkpoint.

The loop owns three invariants:

1. every step is checkpointed before the next model call, so a hard kill is
   recoverable;
2. a policy denial is an observation, not an exception -- the model sees it and
   can adapt;
3. a step budget always terminates the run; there is no unbounded while-True.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import ContextBuilder
from .llm import LLMClient
from .policy import AuditLog, Policy
from .state import RunStore
from .tools import ToolContext, ToolRegistry
from .trace import Tracer
from .types import Decision, LLMResponse, RunState, ToolCall, ToolResult, Usage

SYSTEM_PROMPT = """You are a careful software engineering agent working inside a sandboxed workspace.

Rules:
- Use the provided tools. Never invent file contents; read before you edit.
- Before a rename or signature change, use search_text to find every caller. Do not guess.
- Prefer the smallest change that makes the tests pass.
- After a change, run the tests and look at the actual output.
- If a tool is denied by policy, do not retry the same call; explain what approval you need.
- When the task is complete, reply with a short final answer and no tool calls.

Be concise. Do not narrate a plan you are not going to execute."""


@dataclass
class LoopConfig:
    max_steps: int = 12
    budget_tokens: int = 12_000
    keep_last_turns: int = 6
    price_per_million_in: float = 0.0
    price_per_million_out: float = 0.0
    price_per_million_cache_hit: float = 0.0
    # 0 means unlimited. The loop stops before running tools when exceeded.
    max_cost_usd: float = 0.0
    # A tool in this set ends the run when it returns ok. The tool result
    # becomes the final answer. Used for structured outputs like submit_case.
    terminal_tools: tuple[str, ...] = ()


def estimate_cost(usage: Usage, cfg: LoopConfig) -> float:
    if usage.cache_hit_tokens or usage.cache_miss_tokens:
        hit = usage.cache_hit_tokens
        miss = max(usage.cache_miss_tokens, max(0, usage.tokens_in - hit))
        return (
            hit / 1_000_000 * cfg.price_per_million_cache_hit
            + miss / 1_000_000 * cfg.price_per_million_in
            + usage.tokens_out / 1_000_000 * cfg.price_per_million_out
        )
    return (
        usage.tokens_in / 1_000_000 * cfg.price_per_million_in
        + usage.tokens_out / 1_000_000 * cfg.price_per_million_out
    )


class AgentLoop:
    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry,
        policy: Policy,
        store: RunStore,
        tracer: Tracer,
        config: LoopConfig | None = None,
        builder: ContextBuilder | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.policy = policy
        self.store = store
        self.tracer = tracer
        self.config = config or LoopConfig()
        self.builder = builder or ContextBuilder(
            SYSTEM_PROMPT,
            budget_tokens=self.config.budget_tokens,
            keep_last_turns=self.config.keep_last_turns,
        )
        self.audit = audit

    # -- public ----------------------------------------------------------- #
    def run(
        self,
        task: str,
        workspace: Path,
        run_id: str | None = None,
        resume: bool = False,
        crash_at: int = 0,
    ) -> RunState:
        if resume:
            if not run_id:
                raise ValueError("resume requires a run_id")
            state = self.store.load(run_id)
            if state.status != "running":
                return state
            self.tracer.emit("resume", run_id, state.step, workspace=state.workspace)
        else:
            state = self.store.create(
                task=task,
                workspace=workspace,
                model=getattr(self.llm, "name", "unknown"),
                meta={"max_steps": self.config.max_steps},
            )
            self.tracer.emit(
                "run_start",
                state.run_id,
                0,
                task=task,
                workspace=str(workspace),
                model=getattr(self.llm, "name", "unknown"),
            )

        max_steps = int(state.meta.get("max_steps", self.config.max_steps))
        while state.step < max_steps:
            state.step += 1
            built = self.builder.build(state.task, state.messages)
            if built.stats.compacted:
                self.tracer.emit(
                    "compact",
                    state.run_id,
                    state.step,
                    **built.stats.to_dict(),
                )

            started = time.time()
            response: LLMResponse = self.llm.complete(built.messages, self.tools.specs())
            duration_ms = int((time.time() - started) * 1000)
            call_cost = estimate_cost(response.usage, self.config)
            spent = round(float(state.meta.get("cost_usd", 0.0)) + call_cost, 6)
            state.meta["cost_usd"] = spent
            self.tracer.emit(
                "llm",
                state.run_id,
                state.step,
                duration_ms=duration_ms,
                tokens_in=response.usage.tokens_in,
                tokens_out=response.usage.tokens_out,
                cache_hit_tokens=response.usage.cache_hit_tokens,
                cache_miss_tokens=response.usage.cache_miss_tokens,
                cost_usd=round(call_cost, 6),
                context_tokens=built.stats.after_tokens,
                tool_calls=len(response.tool_calls),
                final=bool(response.final),
                finish_reason=response.finish_reason,
            )

            assistant = {
                "role": "assistant",
                "content": response.final or "",
                "tool_calls": [call.to_dict() for call in response.tool_calls],
            }
            if response.reasoning:
                assistant["reasoning_content"] = response.reasoning
            state.messages.append(assistant)

            if self.config.max_cost_usd > 0 and spent >= self.config.max_cost_usd:
                state.status = "budget_exceeded"
                self.store.save(state)
                self.tracer.emit(
                    "budget_exceeded",
                    state.run_id,
                    state.step,
                    cost_usd=spent,
                    max_cost_usd=self.config.max_cost_usd,
                )
                break

            if response.finish_reason == "length" and response.final:
                # A truncated answer is not an answer. Asking the model to keep
                # going is cheaper and safer than reporting half a sentence as
                # `done`; max_steps still bounds the retries. Only responses
                # without tool calls can reach here (final is None when any
                # tool call is present), so the call/result pairing is intact.
                state.messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your previous answer was cut off by the output token limit. "
                            "Continue from where you stopped, or give a shorter answer."
                        ),
                    }
                )
                self.store.save(state)
                self.tracer.emit(
                    "truncated_final",
                    state.run_id,
                    state.step,
                    finish_reason=response.finish_reason,
                    final=response.final,
                )
                continue

            if response.final:
                state.status = "done"
                state.final = response.final
                self.store.save(state)
                self.tracer.emit("finish", state.run_id, state.step, status="done", final=response.final)
                break

            if not response.tool_calls:
                state.messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your last response was empty. Either call a tool to make progress "
                            "or give a short final answer."
                        ),
                    }
                )
                self.store.save(state)
                self.tracer.emit("empty_response", state.run_id, state.step, finish_reason=response.finish_reason)
                continue

            terminal_result: ToolResult | None = None
            for call in response.tool_calls:
                result = self._execute(call, state, workspace)
                state.messages.append(result.to_message())
                if (
                    terminal_result is None
                    and result.ok
                    and call.name in self.config.terminal_tools
                ):
                    terminal_result = result

            if terminal_result is not None:
                state.status = "done"
                state.final = terminal_result.content
                self.store.save(state)
                self.tracer.emit(
                    "finish",
                    state.run_id,
                    state.step,
                    status="done",
                    final=state.final,
                    terminal=True,
                )
                break

            self.store.save(state)
            self.tracer.emit("checkpoint", state.run_id, state.step, status=state.status)

            if crash_at and state.step >= crash_at:
                self.tracer.emit("crash_simulated", state.run_id, state.step)
                os._exit(137)
        else:
            state.status = "max_steps"
            self.store.save(state)
            self.tracer.emit("finish", state.run_id, state.step, status="max_steps")
        return state

    # -- internals -------------------------------------------------------- #
    def _execute(self, call: ToolCall, state: RunState, workspace: Path) -> ToolResult:
        tool = self.tools.get(call.name)
        ctx = ToolContext(
            workspace=Path(state.workspace),
            run_id=state.run_id,
            step=state.step,
            allowed_modules=self.policy.config.allowed_modules,
        )

        if tool is None:
            result = self.tools.call(call, ctx)
            self._trace_tool(state, call, result, decision=None)
            return result

        decision = self.policy.decide(tool, call.arguments)
        self.policy.record(state.run_id, state.step, call.name, decision)

        if decision.level == "deny":
            result = ToolResult(
                call_id=call.id,
                name=call.name,
                ok=False,
                content=f"Denied by policy: {decision.reason}",
                error_code="policy_denied",
            )
            self._trace_tool(state, call, result, decision=decision)
            return result

        if decision.level == "approval":
            approved = self.policy.request_approval(tool, call.arguments, decision.reason)
            if not approved:
                result = ToolResult(
                    call_id=call.id,
                    name=call.name,
                    ok=False,
                    content=(
                        "Approval was not granted. Do not repeat this call. "
                        "Explain what you would do and why it is safe."
                    ),
                    error_code="policy_denied",
                )
                self._trace_tool(state, call, result, decision=decision)
                return result

        result = self.tools.call(call, ctx)
        self._trace_tool(state, call, result, decision=decision)
        return result

    def _trace_tool(
        self,
        state: RunState,
        call: ToolCall,
        result: ToolResult,
        decision: Decision | None,
    ) -> None:
        self.tracer.emit(
            "tool",
            state.run_id,
            state.step,
            tool=call.name,
            ok=result.ok,
            error_code=result.error_code,
            duration_ms=result.duration_ms,
            decision=decision.level if decision else "none",
            args=call.arguments,
        )
        if decision and decision.level == "deny":
            self.tracer.emit(
                "deny",
                state.run_id,
                state.step,
                tool=call.name,
                reason=decision.reason,
            )
        if self.audit:
            self.audit.write(
                {
                    "run_id": state.run_id,
                    "step": state.step,
                    "tool": call.name,
                    "decision": decision.level if decision else "none",
                    "ok": result.ok,
                    "error_code": result.error_code,
                    "args": call.arguments,
                }
            )
