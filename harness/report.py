"""Render a single run as a self-contained HTML report.

No JavaScript, no external assets. The goal is a file you can attach to a
ticket or open in a browser during an interview.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .state import RunStore
from .trace import Tracer

CSS = """
:root { color-scheme: light; }
body { font-family: -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif;
       margin: 0; background: #f5f7fb; color: #1f2937; }
header { background: #1f3864; color: #fff; padding: 28px 40px; }
header h1 { margin: 0 0 6px; font-size: 24px; }
header p { margin: 0; opacity: .8; font-size: 13px; }
main { padding: 28px 40px 60px; max-width: 1100px; }
.cards { display: flex; gap: 14px; flex-wrap: wrap; margin-bottom: 26px; }
.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px 18px; min-width: 140px; }
.card .label { font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: #6b7280; }
.card .value { font-size: 22px; font-weight: 650; margin-top: 4px; }
table { width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; overflow: hidden; }
th, td { text-align: left; padding: 9px 12px; border-bottom: 1px solid #eef2f7; font-size: 13px; vertical-align: top; }
th { background: #eef2f8; font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: #4b5563; }
tr:last-child td { border-bottom: 0; }
.ok { color: #047857; font-weight: 600; }
.bad { color: #b91c1c; font-weight: 600; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
pre { background: #0f172a; color: #e2e8f0; padding: 18px; border-radius: 10px; overflow-x: auto; white-space: pre-wrap; }
h2 { font-size: 16px; margin: 30px 0 10px; }
.muted { color: #6b7280; }
"""


def _detail(record: dict[str, Any]) -> str:
    kind = record.get("kind")
    if kind == "llm":
        return (
            f"in={record.get('tokens_in', 0)} out={record.get('tokens_out', 0)} "
            f"ctx={record.get('context_tokens', 0)} "
            f"tools={record.get('tool_calls', 0)}"
        )
    if kind == "tool":
        args = json.dumps(record.get("args", {}), ensure_ascii=False)
        return f"{record.get('tool', '')}({args[:160]})"
    if kind == "compact":
        return (
            f"before={record.get('before_tokens', 0)} after={record.get('after_tokens', 0)} "
            f"dropped={record.get('dropped_turns', 0)} truncated={record.get('truncated_results', 0)}"
        )
    if kind == "deny":
        return str(record.get("reason", ""))
    if kind == "budget_exceeded":
        return f"cost={record.get('cost_usd')} max={record.get('max_cost_usd')}"
    return ""


def render_report(run_id: str, tracer: Tracer, store: RunStore, out_path: Path) -> Path:
    state = store.load(run_id)
    summary = tracer.summary(run_id)
    records = tracer.read(run_id)

    rows = []
    for record in records:
        kind = record.get("kind")
        if kind not in ("llm", "tool", "deny", "compact", "budget_exceeded", "finish", "empty_response"):
            continue
        ok = record.get("ok")
        mark = ""
        if ok is True:
            mark = '<span class="ok">ok</span>'
        elif ok is False:
            mark = '<span class="bad">failed</span>'
        rows.append(
            "<tr>"
            f"<td>{record.get('step', 0)}</td>"
            f"<td>{html.escape(str(kind))}</td>"
            f"<td class='mono'>{html.escape(_detail(record))}</td>"
            f"<td>{record.get('duration_ms', 0) or 0}</td>"
            f"<td>{mark}</td>"
            "</tr>"
        )

    status_class = "ok" if state.status == "done" else "bad"
    cards = [
        ("status", f'<span class="{status_class}">{html.escape(state.status)}</span>'),
        ("steps", state.step),
        ("tokens in", summary["tokens_in"]),
        ("tokens out", summary["tokens_out"]),
        (
            "cache hit",
            (
                f"{summary.get('cache_hit_tokens', 0) / (summary.get('cache_hit_tokens', 0) + summary.get('cache_miss_tokens', 0)):.0%}"
                if (summary.get("cache_hit_tokens", 0) + summary.get("cache_miss_tokens", 0))
                else "n/a"
            ),
        ),
        ("cost usd", f"{summary['cost_usd']:.4f}"),
        ("tool calls", summary["tool_calls"]),
        ("denials", summary["policy_denials"]),
        ("compactions", summary["compactions"]),
    ]
    card_html = "".join(
        f'<div class="card"><div class="label">{html.escape(str(label))}</div>'
        f'<div class="value">{value}</div></div>'
        for label, value in cards
    )

    final = state.final or "(no final answer)"
    document = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Harness report - {html.escape(run_id)}</title>
<style>{CSS}</style>
</head>
<body>
<header>
  <h1>Agent Harness 运行报告</h1>
  <p class="mono">{html.escape(run_id)} · {html.escape(state.model)} · {html.escape(state.workspace)}</p>
</header>
<main>
  <div class="cards">{card_html}</div>
  <h2>Timeline</h2>
  <table>
    <thead><tr><th>step</th><th>kind</th><th>detail</th><th>ms</th><th>status</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <h2>Final answer</h2>
  <pre>{html.escape(final)}</pre>
  <p class="muted">Generated by agent-harness-lab. JSONL trace and SQLite state are the source of truth.</p>
</main>
</body>
</html>
"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(document, encoding="utf-8")
    return out_path
