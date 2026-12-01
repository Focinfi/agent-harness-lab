"""Command line interface.

    python -m harness demo
    python -m harness demo --crash-at 3 --yes
    python -m harness resume <run_id>
    python -m harness run "fix the failing test" --workspace ./repo
    python -m harness model-check
    python -m harness runs
    python -m harness trace <run_id>
    python -m harness eval --k 2
    python -m harness doctor
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

from .config import (
    ConfigError,
    ModelConfig,
    load_env_file,
    resolve_model_config,
)
from .context import ContextBuilder
from .eval import (
    check_gate,
    default_tasks,
    format_summary,
    hard_tasks,
    run_eval,
    write_github_summary,
)
from .llm import LLMError, OpenAICompatClient
from .loop import SYSTEM_PROMPT, AgentLoop, LoopConfig
from .investigate import (
    DEFAULT_DATA,
    LABELS,
    run_investigation,
    run_investigation_eval,
)
from .mcp import MCPClient, MCPError, register_mcp_tools
from .policy import AuditLog, Policy, PolicyConfig
from .review import ReviewQueue, roi
from .report import render_report
from .review_webhook import create_server
from .telemetry import export_otlp
from .scripted import ScriptedModel, oracle_plan
from .state import RunStore
from .tools import ToolRegistry, build_default_tools
from .trace import Tracer

DEMO_TASK = "The test suite fails. Find the bug in calculator.py, fix it, and prove the tests pass."
DEMO_TARGET = "calculator.py"
DEMO_OLD = "def subtract(a, b):\n    # BUG: should be a - b\n    return a + b"
DEMO_NEW = "def subtract(a, b):\n    return a - b"
EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "broken_calc"
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _print_header(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def _build(workspace: Path, root: Path, mode: str, ask: bool) -> tuple[RunStore, Tracer, Policy, AuditLog]:
    root.mkdir(parents=True, exist_ok=True)
    store = RunStore(root / "runs.db")
    tracer = Tracer(root / "trace.jsonl")
    audit = AuditLog(root / "audit.jsonl")

    def approver(prompt: str) -> bool:
        print()
        print(prompt)
        answer = input("  approve? [y/N] ").strip().lower()
        return answer in ("y", "yes")

    policy = Policy(
        PolicyConfig(workspace=workspace, mode=mode),
        approver=approver if ask else None,
    )
    return store, tracer, policy, audit


def _loop(
    workspace: Path,
    root: Path,
    llm,
    mode: str,
    ask: bool,
    max_steps: int,
    prices: tuple[float, float] = (0.0, 0.0),
    tools: ToolRegistry | None = None,
    max_cost_usd: float = 0.0,
    cache_hit_price: float = 0.0,
) -> AgentLoop:
    store, tracer, policy, audit = _build(workspace, root, mode, ask)
    return AgentLoop(
        llm=llm,
        tools=tools or ToolRegistry(build_default_tools()),
        policy=policy,
        store=store,
        tracer=tracer,
        config=LoopConfig(
            max_steps=max_steps,
            budget_tokens=12_000,
            price_per_million_in=prices[0],
            price_per_million_out=prices[1],
            price_per_million_cache_hit=cache_hit_price,
            max_cost_usd=max_cost_usd,
        ),
        builder=ContextBuilder(SYSTEM_PROMPT, budget_tokens=12_000),
        audit=audit,
    )


def _demo_llm() -> ScriptedModel:
    return ScriptedModel(
        oracle_plan(DEMO_TARGET, DEMO_OLD, DEMO_NEW),
        name="scripted:oracle",
    )


def _describe_run(state, summary: dict[str, Any]) -> None:
    print(f"run_id     : {state.run_id}")
    print(f"status     : {state.status}   steps: {state.step}")
    print(f"workspace  : {state.workspace}")
    print(f"tokens     : in={summary['tokens_in']} out={summary['tokens_out']}")
    cache_hit = summary.get("cache_hit_tokens", 0)
    cache_miss = summary.get("cache_miss_tokens", 0)
    if cache_hit or cache_miss:
        rate = cache_hit / (cache_hit + cache_miss)
        print(f"cache      : hit={cache_hit} miss={cache_miss} ({rate:.0%})")
    print(f"tools      : {summary['tool_calls']} calls, {summary['policy_denials']} denials")
    print("cost       : " + f"{summary.get('cost_usd', 0.0):.6f}")
    print(f"compactions: {summary['compactions']}")
    print(f"failures   : {summary['failures'] or 'none'}")
    if state.final:
        print()
        print("final answer:")
        print(textwrap.indent(state.final, "  "))


def _resolve_or_report(args: argparse.Namespace, require_key: bool = True) -> ModelConfig | None:
    try:
        return resolve_model_config(
            provider=getattr(args, "provider", None),
            model=getattr(args, "model", None),
            base_url=getattr(args, "base_url", None),
            require_key=require_key,
        )
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        print("hint: python -m harness doctor", file=sys.stderr)
        return None


def cmd_demo(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    workspace = root / "demo"
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    shutil.copytree(EXAMPLES, workspace, dirs_exist_ok=True)

    mode = "auto" if args.yes else "ask"
    print(f"workspace: {workspace}")
    print(f"policy   : mode={mode}" + (" (writes and commands still logged)" if mode == "auto" else ""))

    loop = _loop(workspace, root, _demo_llm(), mode, ask=(mode == "ask"), max_steps=args.max_steps)
    state = loop.run(DEMO_TASK, workspace, crash_at=args.crash_at)
    summary = loop.tracer.summary(state.run_id)

    _print_header("run summary")
    _describe_run(state, summary)

    _print_header("result")
    print((workspace / "calculator.py").read_text(encoding="utf-8"))
    print("tests:", "PASS" if _tests_pass(workspace) else "FAIL")

    if args.crash_at:
        print()
        print(f"Simulated crash after step {args.crash_at}. Resume with:")
        print(f"  python -m harness resume {state.run_id}")
    return 0


def _tests_pass(workspace: Path) -> bool:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
        cwd=str(workspace),
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def cmd_resume(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    store = RunStore(root / "runs.db")
    state = store.load(args.run_id)
    workspace = Path(state.workspace)
    if not workspace.exists():
        print(f"workspace no longer exists: {workspace}", file=sys.stderr)
        return 2

    mode = "auto" if args.yes else "ask"
    prices = (0.0, 0.0)
    cache_hit_price = 0.0
    if args.scripted:
        llm = _demo_llm()
    else:
        config = _resolve_or_report(args)
        if config is None:
            return 2
        if getattr(args, "thinking", None):
            config.thinking = args.thinking
        llm = OpenAICompatClient.from_config(config)
        prices = (config.price_in, config.price_out)
        cache_hit_price = config.price_cache_hit
        print(f"model    : {config.provider}/{config.model} @ {config.base_url}")

    loop = _loop(
        workspace,
        root,
        llm,
        mode,
        ask=(mode == "ask"),
        max_steps=args.max_steps,
        prices=prices,
        cache_hit_price=cache_hit_price,
    )
    state = loop.run(state.task, workspace, run_id=args.run_id, resume=True)
    summary = loop.tracer.summary(state.run_id)
    _print_header("resumed run")
    _describe_run(state, summary)
    print("tests:", "PASS" if _tests_pass(workspace) else "FAIL")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(f"workspace not found: {workspace}", file=sys.stderr)
        return 2
    if args.scripted:
        print("--scripted only supports the built-in demo task; use the demo command instead.", file=sys.stderr)
        return 2

    config = _resolve_or_report(args)
    if config is None:
        return 2
    if args.thinking:
        config.thinking = args.thinking

    print(f"model    : {config.provider}/{config.model} @ {config.base_url}")
    print(f"thinking : {config.thinking}   max_tokens: {config.max_tokens}   timeout: {config.timeout_s}s")
    print(f"workspace: {workspace}")

    mode = "auto" if args.yes else "ask"

    registry = ToolRegistry(build_default_tools())
    clients: list[MCPClient] = []
    try:
        for command in args.mcp:
            client = MCPClient(command, cwd=Path.cwd())
            client.start()
            clients.append(client)
            added = register_mcp_tools(registry, client)
            print(f"mcp      : {command} -> {len(added)} tools ({', '.join(added)})")
    except MCPError as exc:
        for client in clients:
            client.close()
        print(f"MCP error: {exc}", file=sys.stderr)
        return 4

    loop = _loop(
        workspace,
        Path(args.root).resolve(),
        OpenAICompatClient.from_config(config),
        mode,
        ask=(mode == "ask"),
        max_steps=args.max_steps,
        prices=(config.price_in, config.price_out),
        tools=registry,
        max_cost_usd=args.max_cost,
        cache_hit_price=config.price_cache_hit,
    )
    try:
        state = loop.run(args.task, workspace)
    except LLMError as exc:
        print(f"LLM error: {exc}", file=sys.stderr)
        latest = loop.store.list(1)
        if latest:
            print(
                f"partial run saved: {latest[0]['run_id']} (status={latest[0]['status']}); "
                "fix the problem and resume with: python -m harness resume <run_id>",
                file=sys.stderr,
            )
        return 3
    finally:
        for client in clients:
            client.close()
    summary = loop.tracer.summary(state.run_id)
    _print_header("run summary")
    _describe_run(state, summary)
    return 0 if state.status == "done" else 1


def cmd_model_check(args: argparse.Namespace) -> int:
    config = _resolve_or_report(args)
    if config is None:
        return 2
    if args.thinking:
        config.thinking = args.thinking

    print("provider :", config.provider)
    print("base_url :", config.base_url)
    print("model    :", config.model)
    print("api_key  :", config.masked_key())
    print("thinking :", config.thinking)
    print()

    client = OpenAICompatClient.from_config(config)
    tools = [
        {
            "name": "ping",
            "description": "Health check tool. Call it with the integer 42.",
            "parameters": {
                "type": "object",
                "properties": {
                    "value": {"type": "integer", "description": "Must be 42"},
                },
                "required": ["value"],
                "additionalProperties": False,
            },
        }
    ]
    messages = [
        {"role": "system", "content": "You are a connectivity probe. Follow the instruction exactly."},
        {
            "role": "user",
            "content": "Call the ping tool exactly once with value 42. Do not answer with plain text.",
        },
    ]
    started = time.time()
    try:
        response = client.complete(messages, tools)
    except LLMError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 3
    elapsed = int((time.time() - started) * 1000)

    print(f"latency  : {elapsed} ms")
    print(f"tokens   : in={response.usage.tokens_in} out={response.usage.tokens_out}")
    print(f"finish   : {response.finish_reason or '(unknown)'}")
    if response.reasoning:
        print(f"reasoning: {len(response.reasoning)} chars")
    if response.tool_calls:
        for call in response.tool_calls:
            print(f"tool_call: {call.name}({json.dumps(call.arguments, ensure_ascii=False)})")
        print()
        print("RESULT: PASS - the endpoint is reachable and tool calling works")
        return 0

    print()
    print("model text:", response.final)
    print("RESULT: WARN - connected, but the model did not call the tool.")
    print("        Some models need a stronger instruction or tool_choice=required.")
    return 0




def cmd_investigate(args: argparse.Namespace) -> int:
    config = _resolve_or_report(args)
    if config is None:
        return 2
    if args.thinking:
        config.thinking = args.thinking

    mode = "auto" if args.yes else "ask"

    def approver(prompt: str) -> bool:
        print()
        print(prompt)
        answer = input("  approve? [y/N] ").strip().lower()
        return answer in ("y", "yes")

    print(f"model    : {config.provider}/{config.model} @ {config.base_url}")
    print(f"alert    : {args.alert_id}")
    print(f"policy   : mode={mode}")
    result = run_investigation(
        alert_id=args.alert_id,
        llm=OpenAICompatClient.from_config(config),
        root=Path(args.root).resolve(),
        data_path=Path(args.data),
        mode=mode,
        approver=approver if mode == "ask" else None,
        max_steps=args.max_steps,
        prices=(config.price_in, config.price_out),
        review_mode=args.review,
        max_cost_usd=args.max_cost,
        cache_hit_price=config.price_cache_hit,
    )
    _print_header("investigation")
    print(f"status   : {result.status}   steps: {result.steps}")
    print(f"tokens   : in={result.tokens_in} out={result.tokens_out}")
    cache_tokens = getattr(result, "cache_hit_tokens", 0)
    miss_tokens = getattr(result, "cache_miss_tokens", 0)
    if cache_tokens or miss_tokens:
        rate = cache_tokens / (cache_tokens + miss_tokens)
        print(f"cache    : hit={cache_tokens} miss={miss_tokens} ({rate:.0%})")
    print("cost     : " + f"{result.cost_usd:.6f}")
    print(f"review   : {result.review_id or '(none)'}")
    if result.error:
        print(f"error    : {result.error}")
    if result.case is None:
        print("no case submitted")
        return 1
    print(json.dumps(result.case, ensure_ascii=False, indent=2))
    if args.review == "queue" and result.case.get("decision") == "escalate":
        print()
        print("next: python -m harness review list")
        print(f"      python -m harness review show {result.review_id}")
    return 0


def cmd_investigate_eval(args: argparse.Namespace) -> int:
    config = _resolve_or_report(args)
    if config is None:
        return 2
    if args.thinking:
        config.thinking = args.thinking

    root = Path(args.root).resolve() / "investigation-eval"
    print(f"model    : {config.provider}/{config.model} @ {config.base_url}")
    print(f"cases    : {len(LABELS)}")
    report = run_investigation_eval(
        llm=OpenAICompatClient.from_config(config),
        root=root,
        data_path=Path(args.data),
        max_steps=args.max_steps,
        prices=(config.price_in, config.price_out),
    )
    print()
    print(f"{'alert':<12} {'expected':<12} {'actual':<12} {'ok':<4} {'steps':>6}")
    print("-" * 52)
    for alert_id, row in report["decisions"].items():
        ok = row["expected"] == row["actual"]
        print(
            f"{alert_id:<12} {str(row['expected']):<12} {str(row['actual']):<12} "
            f"{'Y' if ok else 'N':<4} {row['steps']:>6}"
        )
    print()
    print(f"decision accuracy: {report['decision_accuracy']:.2f}")
    print(f"avg steps        : {report['avg_steps']}")
    print(f"avg tokens       : {report['avg_tokens']}")
    print("total cost       : " + f"{report['total_cost_usd']:.4f}")
    print(f"report           : {root / 'report.json'}")
    return 0


def _review_queue(args: argparse.Namespace) -> ReviewQueue:
    return ReviewQueue(Path(args.root).resolve() / "review.db")


def cmd_review_list(args: argparse.Namespace) -> int:
    queue = _review_queue(args)
    try:
        items = queue.list(status=args.status, limit=args.limit)
    finally:
        queue.close()
    if not items:
        print("queue is empty")
        return 0
    print(f"{'id':<26} {'alert':<11} {'decision':<10} {'status':<9} {'cost':>9}  created")
    print("-" * 86)
    for item in items:
        print(
            f"{item.id:<26} {item.alert_id:<11} {item.decision:<10} {item.status:<9} "
            f"{item.cost_usd:>9.4f}  {item.created_at[:19]}"
        )
    return 0


def cmd_review_show(args: argparse.Namespace) -> int:
    queue = _review_queue(args)
    try:
        item = queue.get(args.item_id)
    finally:
        queue.close()
    if item is None:
        print(f"review item not found: {args.item_id}", file=sys.stderr)
        return 2
    print(f"id       : {item.id}")
    print(f"alert    : {item.alert_id}")
    print(f"status   : {item.status}")
    print(f"reviewer : {item.reviewer or '(pending)'}")
    print(f"created  : {item.created_at}")
    print(f"decided  : {item.decided_at or '(pending)'}")
    print(f"cost     : " + f"{item.cost_usd:.6f}" + f"   steps: {item.steps}")
    if item.note:
        print(f"note     : {item.note}")
    print()
    print(json.dumps(item.case, ensure_ascii=False, indent=2))
    return 0


def cmd_review_decide(args: argparse.Namespace) -> int:
    queue = _review_queue(args)
    try:
        item = queue.decide(
            args.item_id,
            action=args.action,
            reviewer=args.reviewer,
            note=args.note,
        )
    except (KeyError, ValueError) as exc:
        print(f"cannot decide: {exc}", file=sys.stderr)
        return 2
    finally:
        queue.close()
    print(f"{item.id} -> {item.status} (reviewer={item.reviewer})")
    print(f"case file: {item.final_path}")
    return 0



def cmd_review_serve(args: argparse.Namespace) -> int:
    queue_path = Path(args.root).resolve() / "review.db"
    server = create_server(
        queue_path,
        token=args.token,
        feishu_token=args.feishu_token,
        host=args.host,
        port=args.port,
    )
    host, port = server.server_address[:2]
    print(f"listening on http://{host}:{port}")
    print("endpoints : /health /metrics /queue /items/<id> /decide /webhooks/feishu")
    print(f"queue db  : {queue_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0

def cmd_review_metrics(args: argparse.Namespace) -> int:
    queue = _review_queue(args)
    try:
        metrics = queue.metrics()
    finally:
        queue.close()
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


def cmd_review_roi(args: argparse.Namespace) -> int:
    queue = _review_queue(args)
    try:
        metrics = queue.metrics()
    finally:
        queue.close()
    result = roi(
        metrics,
        manual_minutes=args.manual_minutes,
        review_minutes=args.review_minutes,
        hourly_rate_cny=args.hourly_rate,
        usd_cny=args.usd_cny,
        monthly_volume=args.volume,
    )
    print(f"{'item':<28} {'value':>14}")
    print("-" * 44)
    for key, value in result.items():
        print(f"{key:<28} {value:>14}")
    return 0

def cmd_mcp_tools(args: argparse.Namespace) -> int:
    client = None
    try:
        client = MCPClient(args.server, cwd=Path.cwd())
        client.start()
        tools = client.list_tools()
    except MCPError as exc:
        print(f"MCP error: {exc}", file=sys.stderr)
        if client:
            client.close()
        return 4
    try:
        print(f"server  : {client.server_info.get('name')} (protocol {client.protocol_version})")
        print(f"tools   : {len(tools)}")
        for tool in tools:
            read_only = (tool.get("annotations") or {}).get("readOnlyHint", True)
            kind = "read " if read_only else "write"
            print(f"  {tool['name']:<26} {kind}  {tool.get('description', '')[:80]}")
    finally:
        client.close()
    return 0

def cmd_runs(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    store = RunStore(root / "runs.db")
    rows = store.list(args.limit)
    if not rows:
        print("no runs yet. Try: python -m harness demo")
        return 0
    print(f"{'run_id':<30} {'status':<10} {'step':>4}  {'updated_at':<25} task")
    for row in rows:
        print(
            f"{row['run_id']:<30} {row['status']:<10} {row['step']:>4}  "
            f"{row['updated_at']:<25} {row['task'][:50]}"
        )
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    tracer = Tracer(root / "trace.jsonl")
    records = tracer.read(args.run_id)
    if not records:
        print(f"no trace for {args.run_id}", file=sys.stderr)
        return 2
    summary = tracer.summary(args.run_id)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.otel:
        payload = export_otlp(args.run_id, records, Path(args.otel))
        spans = len(payload.get("resourceSpans", [{}])[0].get("scopeSpans", [{}])[0].get("spans", []))
        print(f"\notlp     : {Path(args.otel).resolve()} ({spans} spans)")
    print()
    print(f"last {min(args.tail, len(records))} events:")
    for record in records[-args.tail :]:
        detail = {
            k: v
            for k, v in record.items()
            if k not in ("ts", "run_id", "step", "kind") and v not in (None, "", 0, False)
        }
        print(f"  {record['ts'][11:19]} step={record['step']} {record['kind']:<12} {json.dumps(detail, ensure_ascii=False)[:180]}")
    return 0



def cmd_report(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    store = RunStore(root / "runs.db")
    tracer = Tracer(root / "trace.jsonl")
    out = Path(args.out) if args.out else Path(f"report-{args.run_id}.html")
    try:
        path = render_report(args.run_id, tracer, store, out)
    except KeyError:
        print(f"run not found: {args.run_id}", file=sys.stderr)
        return 2
    finally:
        store.close()
    print(f"report: {path.resolve()}")
    return 0

def cmd_eval(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve() / "eval"
    suite = args.suite
    if suite == "easy":
        tasks = default_tasks()
    elif suite == "hard":
        tasks = hard_tasks()
    else:
        tasks = default_tasks() + hard_tasks()

    if args.only:
        tasks = [task for task in tasks if task.id == args.only]
        if not tasks:
            print(f"unknown task id: {args.only}", file=sys.stderr)
            return 2

    if suite in ("hard", "all") and not args.live:
        print("the hard suite requires --live (there is no scripted oracle for it)", file=sys.stderr)
        return 2

    if args.live:
        config = _resolve_or_report(args)
        if config is None:
            return 2
        if args.thinking:
            config.thinking = args.thinking
        print(f"live model: {config.provider}/{config.model} (thinking={config.thinking})")
        factory = lambda task: OpenAICompatClient.from_config(config)  # noqa: E731
        if args.models.strip() == "deepseek" or (suite != "easy" and args.models == "all"):
            models = {"deepseek": factory}
        else:
            models = _select_models(args.models)
            models["deepseek"] = factory
    else:
        models = _select_models(args.models)

    max_steps = 16 if suite in ("hard", "all") else 10
    prices = (0.0, 0.0)
    cache_hit_price = 0.0
    if args.live:
        prices = (config.price_in, config.price_out)
        cache_hit_price = config.price_cache_hit
    print(f"running {len(tasks)} tasks x {len(models)} models x k={args.k} (suite={suite}, max_steps={max_steps}) ...")
    report = run_eval(
        root,
        k=args.k,
        models=models,
        tasks=tasks,
        max_steps=max_steps,
        prices=prices,
        cache_hit_price=cache_hit_price,
    )
    print()
    print(f"{'model':<12} {'pass@1':>8} {'pass@k':>8} {'runs':>5} {'avg_steps':>10} {'avg_tokens':>11} {'cost':>10}")
    print("-" * 72)
    for name, data in report["models"].items():
        print(
            f"{name:<12} {data['pass@1']:>8.2f} {data['pass@k']:>8.2f} "
            f"{data['runs']:>5} {data['avg_steps']:>10} {data['avg_tokens']:>11} "
            f"{data['total_cost_usd']:>9.4f}"
        )
    print()
    print(f"report: {root / 'report.json'}")
    failures = report["models"].get("blind", {}).get("failures", [])
    if failures:
        print()
        print("example failure caught by the grader (blind):")
        print(textwrap.indent(failures[0]["detail"][:400], "  "))

    gate = None
    if args.gate_model:
        gate = check_gate(report, args.gate_model, args.min_accuracy, args.max_cost)
        print()
        print(f"gate model : {gate.model}")
        print(f"accuracy   : {gate.accuracy:.2f} (min {args.min_accuracy:.2f})")
        print(f"cost       : USD {gate.cost_usd:.4f} (max {args.max_cost:.4f})")
        print("GATE       : " + ("PASS" if gate.passed else "FAIL"))
        for reason in gate.reasons:
            print(f"  - {reason}")

    summary_path = write_github_summary(format_summary(report, gate))
    if summary_path:
        print(f"summary    : {summary_path}")

    if gate is not None and not gate.passed:
        return 1
    return 0


def _select_models(names: str):
    from .eval import default_models

    models = default_models()
    if names == "all":
        return models
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    unknown = [n for n in wanted if n not in models]
    if unknown:
        raise SystemExit(f"unknown model(s): {unknown}; choose from {list(models)}")
    return {n: models[n] for n in wanted}


def cmd_doctor(args: argparse.Namespace) -> int:
    print(f"python      : {sys.version.split()[0]}")
    print(f"cwd         : {Path.cwd()}")
    print(f"project     : {PROJECT_ROOT}")
    print(f"harness root: {Path(args.root).resolve()}")
    print(f"tools       : {', '.join(sorted(t.name for t in build_default_tools()))}")
    print(f".env (cwd)  : {'found' if (Path.cwd() / '.env').is_file() else 'not found'}")
    print(f".env (proj) : {'found' if (PROJECT_ROOT / '.env').is_file() else 'not found'}")
    print()

    config = _resolve_or_report(args, require_key=False)
    if config is None:
        return 2
    for key, value in config.describe().items():
        print(f"{key:<12}: {value}")
    if not config.has_key:
        print()
        print("No API key yet. Put DEEPSEEK_API_KEY=... in .env, then run:")
        print("  python -m harness model-check")
    try:
        Path(args.root).mkdir(parents=True, exist_ok=True)
        probe = Path(args.root) / ".doctor"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print()
        print("write access : ok")
    except OSError as exc:
        print(f"write access : FAILED ({exc})")
        return 1
    return 0


def _add_model_args(p: argparse.ArgumentParser, thinking: bool = False) -> None:
    p.add_argument("--provider", default=None, help="deepseek (default) | openai | custom")
    p.add_argument("--model", default=None, help="model id, e.g. deepseek-flash")
    p.add_argument("--base-url", default=None, help="override the OpenAI-compatible base URL")
    if thinking:
        p.add_argument("--thinking", choices=["auto", "enabled", "disabled"], default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harness", description="A small agent harness built from scratch.")
    parser.add_argument("--root", default=".harness", help="state directory (default: .harness)")
    sub = parser.add_subparsers(dest="command", required=True)

    def allow_root_after_command(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    demo = sub.add_parser("demo", help="run the offline demo on a broken calculator repo")
    demo.add_argument("--yes", action="store_true", help="auto-approve writes and commands")
    demo.add_argument("--ask", action="store_true", help="ask for approval interactively")
    demo.add_argument("--crash-at", type=int, default=0, help="simulate a hard kill after N steps")
    demo.add_argument("--max-steps", type=int, default=12)
    allow_root_after_command(demo)
    demo.set_defaults(func=cmd_demo)

    resume = sub.add_parser("resume", help="resume a checkpointed run")
    resume.add_argument("run_id")
    resume.add_argument("--yes", action="store_true")
    resume.add_argument("--ask", action="store_true")
    resume.add_argument("--scripted", action="store_true", help="use the demo scripted model")
    resume.add_argument("--max-steps", type=int, default=12)
    _add_model_args(resume, thinking=True)
    allow_root_after_command(resume)
    resume.set_defaults(func=cmd_resume)

    run = sub.add_parser("run", help="run a task against a real LLM")
    run.add_argument("task")
    run.add_argument("--workspace", default=".")
    run.add_argument("--yes", action="store_true")
    run.add_argument("--ask", action="store_true")
    run.add_argument("--scripted", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--max-steps", type=int, default=12)
    run.add_argument("--mcp", action="append", default=[], help="MCP server command (repeatable)")
    run.add_argument("--max-cost", type=float, default=0.0, help="stop when the run costs this many USD (0 = off)")
    _add_model_args(run, thinking=True)
    allow_root_after_command(run)
    run.set_defaults(func=cmd_run)

    check = sub.add_parser("model-check", help="verify the configured model and tool calling")
    _add_model_args(check, thinking=True)
    allow_root_after_command(check)
    check.set_defaults(func=cmd_model_check)


    investigate = sub.add_parser("investigate", help="run the alert-triage harness on one alert")
    investigate.add_argument("alert_id")
    investigate.add_argument("--data", default=str(DEFAULT_DATA), help="chain dataset JSON")
    investigate.add_argument("--yes", action="store_true")
    investigate.add_argument("--ask", action="store_true")
    investigate.add_argument("--max-steps", type=int, default=10)
    investigate.add_argument("--review", choices=["auto", "queue"], default="queue")
    investigate.add_argument("--max-cost", type=float, default=0.0)
    _add_model_args(investigate, thinking=True)
    allow_root_after_command(investigate)
    investigate.set_defaults(func=cmd_investigate)

    investigate_eval = sub.add_parser("investigate-eval", help="run the labelled alert-triage evaluation")
    investigate_eval.add_argument("--data", default=str(DEFAULT_DATA))
    investigate_eval.add_argument("--max-steps", type=int, default=10)
    _add_model_args(investigate_eval, thinking=True)
    allow_root_after_command(investigate_eval)
    investigate_eval.set_defaults(func=cmd_investigate_eval)


    review = sub.add_parser("review", help="human review queue")
    review_sub = review.add_subparsers(dest="review_command", required=True)

    review_list = review_sub.add_parser("list", help="list review items")
    review_list.add_argument("--status", choices=["pending", "approved", "rejected", "modified"])
    review_list.add_argument("--limit", type=int, default=20)
    allow_root_after_command(review_list)
    review_list.set_defaults(func=cmd_review_list)

    review_show = review_sub.add_parser("show", help="show one review item and its case")
    review_show.add_argument("item_id")
    allow_root_after_command(review_show)
    review_show.set_defaults(func=cmd_review_show)

    review_decide = review_sub.add_parser("decide", help="approve, reject or modify a case")
    review_decide.add_argument("item_id")
    review_decide.add_argument("--action", choices=["approve", "reject", "modify"], required=True)
    review_decide.add_argument("--reviewer", default="human")
    review_decide.add_argument("--note", default="")
    allow_root_after_command(review_decide)
    review_decide.set_defaults(func=cmd_review_decide)


    review_serve = review_sub.add_parser("serve", help="serve the review queue over HTTP")
    review_serve.add_argument("--host", default="127.0.0.1")
    review_serve.add_argument("--port", type=int, default=8765)
    review_serve.add_argument("--token", default="", help="bearer token for API calls")
    review_serve.add_argument("--feishu-token", default="", help="verification token for Feishu callbacks")
    allow_root_after_command(review_serve)
    review_serve.set_defaults(func=cmd_review_serve)

    review_metrics = review_sub.add_parser("metrics", help="queue metrics")
    allow_root_after_command(review_metrics)
    review_metrics.set_defaults(func=cmd_review_metrics)

    review_roi = review_sub.add_parser("roi", help="compare with the manual process")
    review_roi.add_argument("--manual-minutes", type=float, default=25.0)
    review_roi.add_argument("--review-minutes", type=float, default=5.0)
    review_roi.add_argument("--hourly-rate", type=float, default=300.0)
    review_roi.add_argument("--usd-cny", type=float, default=7.2)
    review_roi.add_argument("--volume", type=int, default=1000)
    allow_root_after_command(review_roi)
    review_roi.set_defaults(func=cmd_review_roi)

    mcp = sub.add_parser("mcp", help="inspect an MCP server")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    mcp_tools = mcp_sub.add_parser("tools", help="list tools exposed by an MCP server")
    mcp_tools.add_argument("--server", required=True, help="command that starts the MCP server")
    allow_root_after_command(mcp_tools)
    mcp_tools.set_defaults(func=cmd_mcp_tools)

    runs = sub.add_parser("runs", help="list recent runs")
    runs.add_argument("--limit", type=int, default=20)
    allow_root_after_command(runs)
    runs.set_defaults(func=cmd_runs)


    report = sub.add_parser("report", help="render a run as a self-contained HTML report")
    report.add_argument("run_id")
    report.add_argument("--out", default=None)
    allow_root_after_command(report)
    report.set_defaults(func=cmd_report)

    trace = sub.add_parser("trace", help="print trace summary and recent events")
    trace.add_argument("run_id")
    trace.add_argument("--tail", type=int, default=15)
    trace.add_argument("--otel", default=None, help="also write an OTLP/JSON file")
    allow_root_after_command(trace)
    trace.set_defaults(func=cmd_trace)

    ev = sub.add_parser("eval", help="run the evaluation suite")
    ev.add_argument("--k", type=int, default=2)
    ev.add_argument("--models", default="all", help="comma separated: oracle,lazy,blind,deepseek (with --live)")
    ev.add_argument("--live", action="store_true", help="also run the configured real model")
    ev.add_argument("--suite", choices=["easy", "hard", "all"], default="easy", help="task suite (hard requires --live)")
    ev.add_argument("--only", default=None, help="run a single task id")
    ev.add_argument("--gate-model", default=None, help="fail the command if this model misses the thresholds")
    ev.add_argument("--min-accuracy", type=float, default=0.0)
    ev.add_argument("--max-cost", type=float, default=0.0, help="max total USD for the gated model")
    _add_model_args(ev, thinking=True)
    allow_root_after_command(ev)
    ev.set_defaults(func=cmd_eval)

    doctor = sub.add_parser("doctor", help="check the local environment")
    _add_model_args(doctor)
    allow_root_after_command(doctor)
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    load_env_file(Path.cwd() / ".env")
    load_env_file(PROJECT_ROOT / ".env")

    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
