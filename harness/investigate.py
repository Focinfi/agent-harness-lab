"""Alert triage harness: turn a compliance SOP into a bounded agent run.

This is the business-process counterpart of the coding demo. The agent gets a
read-only chain dataset over MCP, a fixed investigation SOP, and exactly one
terminal tool (submit_case). A case is only accepted if it matches the schema,
cites real evidence references, and the write is approved by policy.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .context import ContextBuilder
from .llm import LLMClient
from .loop import AgentLoop, LoopConfig
from .mcp import MCPClient, MCPError, register_mcp_tools
from .policy import AuditLog, Policy, PolicyConfig
from .review import ReviewQueue
from .state import RunStore
from .tools import Tool, ToolRegistry
from .trace import Tracer

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = PROJECT_ROOT / "examples" / "chain_data" / "alerts.json"

CASE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "alert_id": {"type": "string", "minLength": 1},
        "decision": {"type": "string", "enum": ["escalate", "close", "needs_info"]},
        "severity": {"type": "string", "enum": ["low", "medium", "high"]},
        "evidence": {
            "type": "array",
            "minItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "ref": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["source", "ref", "note"],
                "additionalProperties": False,
            },
        },
        "rationale": {"type": "string", "minLength": 20},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "required": ["alert_id", "decision", "severity", "evidence", "rationale", "confidence"],
    "additionalProperties": False,
}

INVESTIGATOR_PROMPT = """You are a compliance investigation agent for a digital-asset payments desk.

Follow this SOP, in order:
1. Pull the alert, its transaction and its account. Use the MCP tools: mcp_get_alert,
   mcp_get_transaction, mcp_account_profile, mcp_search_transactions, mcp_list_alerts.
2. Check both sides of the flow: the account that triggered the alert and the counterparty.
   Look for structuring, rapid pass-through, round trips, new or unlabelled wallets,
   and links to other open alerts.
3. Decide one of: escalate (needs human review), close (no action), needs_info
   (evidence is insufficient; say exactly what is missing).
4. Call submit_case exactly once with the final JSON. This is the only accepted output.
   Evidence must cite real ids or hashes from the tools, at least two of them.

Decision rubric, apply in order:
1. Closed alerts stay closed. If alert.status is "closed", return close. Do not
   re-open it because a counterparty looks risky later. Only a transaction with
   timestamp strictly later than alert.created_at counts as new activity; the
   transaction that triggered the alert is the original event, not new activity.
2. Escalate when the evidence confirms a high-risk pattern: structuring, round
   trip, sanctions hit, a large transfer to a new or unlabelled high-risk wallet,
   or an open alert that is linked to such a wallet.
3. needs_info when the tool output cannot confirm or refute the rule. Say exactly
   what is missing and which tool would provide it.
4. Otherwise close.

Rules:
- You are read-only. Never invent transactions, accounts or hashes.
- Mention which rubric step you applied in the rationale.
- Keep the rationale to a short paragraph a human reviewer can check.
"""


@dataclass
class Investigation:
    alert_id: str
    case: dict[str, Any] | None
    status: str
    run_id: str
    steps: int
    tokens_in: int
    tokens_out: int
    cache_hit_tokens: int
    cache_miss_tokens: int
    cost_usd: float
    duration_ms: int
    evidence_count: int = 0
    review_id: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "case": self.case,
            "status": self.status,
            "run_id": self.run_id,
            "steps": self.steps,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cache_hit_tokens": self.cache_hit_tokens,
            "cache_miss_tokens": self.cache_miss_tokens,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
            "evidence_count": self.evidence_count,
            "review_id": self.review_id,
            "error": self.error,
        }


def build_submit_case_tool(case_dir: Path, expected_alert: str) -> Tool:
    def handler(args: dict[str, Any], ctx) -> str:
        if args.get("alert_id") != expected_alert:
            raise ValueError(
                f"alert_id must be {expected_alert!r}; got {args.get('alert_id')!r}"
            )
        case_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(args, ensure_ascii=False, indent=2)
        (case_dir / f"{expected_alert}.json").write_text(payload + "\n", encoding="utf-8")
        return payload

    return Tool(
        name="submit_case",
        description=(
            "Submit the final investigation case as JSON. This ends the run. "
            "Required: alert_id, decision, severity, evidence (>=2 items with source/ref/note), "
            "rationale, confidence."
        ),
        parameters=CASE_SCHEMA,
        handler=handler,
        risk="write",
    )


def default_mcp_command(data_path: Path = DEFAULT_DATA) -> list[str]:
    return [sys.executable, "-m", "harness.mcp.server", "--data", str(Path(data_path).resolve())]


def run_investigation(
    alert_id: str,
    llm: LLMClient,
    root: Path,
    data_path: Path = DEFAULT_DATA,
    mcp_command: list[str] | None = None,
    mode: str = "auto",
    approver: Callable[[str], bool] | None = None,
    max_steps: int = 10,
    prices: tuple[float, float] = (0.3, 1.2),
    review_mode: str = "auto",
    max_cost_usd: float = 0.0,
    cache_hit_price: float = 0.0,
) -> Investigation:
    if review_mode not in ("auto", "queue"):
        raise ValueError("review_mode must be auto or queue")
    root = Path(root)
    workspace = root / "alerts" / alert_id
    workspace.mkdir(parents=True, exist_ok=True)
    pending_path = workspace / "cases" / "pending" / f"{alert_id}.json"
    final_path = workspace / "cases" / f"{alert_id}.json"

    store = RunStore(root / "runs.db")
    tracer = Tracer(root / "trace.jsonl")
    audit = AuditLog(root / "audit.jsonl")
    client = MCPClient(mcp_command or default_mcp_command(data_path), cwd=PROJECT_ROOT)
    started = time.time()
    state = None
    try:
        client.start()
        registry = ToolRegistry()
        register_mcp_tools(registry, client)
        registry.register(build_submit_case_tool(pending_path.parent, alert_id))

        loop = AgentLoop(
            llm=llm,
            tools=registry,
            policy=Policy(
                PolicyConfig(workspace=workspace, mode=mode),
                approver=approver,
            ),
            store=store,
            tracer=tracer,
            config=LoopConfig(
                max_steps=max_steps,
                budget_tokens=16_000,
                price_per_million_in=prices[0],
                price_per_million_out=prices[1],
                price_per_million_cache_hit=cache_hit_price,
                terminal_tools=("submit_case",),
                max_cost_usd=max_cost_usd,
            ),
            builder=ContextBuilder(INVESTIGATOR_PROMPT, budget_tokens=16_000),
            audit=audit,
        )
        prompt = (
            f"Investigate alert {alert_id}. Gather evidence from the chain tools, "
            "then call submit_case with the final case JSON."
        )
        state = loop.run(prompt, workspace)
        summary = tracer.summary(state.run_id)
    except MCPError as exc:
        return Investigation(
            alert_id=alert_id,
            case=None,
            status="mcp_error",
            run_id="",
            steps=0,
            tokens_in=0,
            tokens_out=0,
            cache_hit_tokens=0,
            cache_miss_tokens=0,
            cost_usd=0.0,
            duration_ms=int((time.time() - started) * 1000),
            error=str(exc),
        )
    finally:
        client.close()
        store.close()

    case = None
    error = ""
    if state.final:
        try:
            case = json.loads(state.final)
        except json.JSONDecodeError as exc:
            error = f"final answer is not JSON: {exc}"

    review_id = ""
    if case is not None:
        queue = ReviewQueue(root / "review.db")
        try:
            review_id = queue.enqueue(
                case=case,
                run_id=state.run_id,
                pending_path=pending_path,
                final_path=final_path,
                cost_usd=summary["cost_usd"],
                steps=state.step,
            )
            if review_mode == "auto" or case.get("decision") != "escalate":
                queue.decide(review_id, "approve", reviewer="auto", note="auto-approved")
        finally:
            queue.close()

    return Investigation(
        alert_id=alert_id,
        case=case,
        status=state.status,
        run_id=state.run_id,
        steps=state.step,
        tokens_in=summary["tokens_in"],
        tokens_out=summary["tokens_out"],
        cache_hit_tokens=summary.get("cache_hit_tokens", 0),
        cache_miss_tokens=summary.get("cache_miss_tokens", 0),
        cost_usd=summary["cost_usd"],
        duration_ms=int((time.time() - started) * 1000),
        evidence_count=len(case.get("evidence") or []) if case else 0,
        review_id=review_id,
        error=error,
    )


# Labels follow the rubric in INVESTIGATOR_PROMPT and docs/alert-triage-sop.md.
# alert_003 was initially labelled needs_info; the rubric makes it escalate
# because the account is linked to the same unlabelled high-risk wallet.
LABELS: dict[str, str] = {
    "alert_001": "escalate",
    "alert_002": "escalate",
    "alert_003": "escalate",
    "alert_004": "escalate",
    "alert_005": "close",
    "alert_006": "close",
}


@dataclass
class InvestigationEval:
    runs: list[Investigation] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        total = len(self.runs)
        correct = sum(
            1
            for run in self.runs
            if run.case and run.case.get("decision") == LABELS.get(run.alert_id)
        )
        return {
            "cases": total,
            "decision_accuracy": round(correct / total, 4) if total else 0.0,
            "avg_steps": round(sum(r.steps for r in self.runs) / total, 2) if total else 0.0,
            "avg_tokens": round(
                sum(r.tokens_in + r.tokens_out for r in self.runs) / total, 1
            ) if total else 0.0,
            "total_cost_usd": round(sum(r.cost_usd for r in self.runs), 6),
            "decisions": {
                r.alert_id: {
                    "expected": LABELS.get(r.alert_id),
                    "actual": (r.case or {}).get("decision"),
                    "status": r.status,
                    "steps": r.steps,
                }
                for r in self.runs
            },
        }


def run_investigation_eval(
    llm: LLMClient,
    root: Path,
    data_path: Path = DEFAULT_DATA,
    max_steps: int = 10,
    prices: tuple[float, float] = (0.3, 1.2),
) -> dict[str, Any]:
    root = Path(root)
    evaluation = InvestigationEval()
    for alert_id in LABELS:
        evaluation.runs.append(
            run_investigation(
                alert_id=alert_id,
                llm=llm,
                root=root / alert_id,
                data_path=data_path,
                mode="auto",
                max_steps=max_steps,
                prices=prices,
            )
        )
    report = evaluation.summary()
    (root / "report.json").write_text(
        json.dumps({"summary": report, "runs": [r.to_dict() for r in evaluation.runs]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report
