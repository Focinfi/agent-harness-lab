import tempfile
import unittest
from pathlib import Path

from harness.report import render_report
from harness.state import RunStore
from harness.trace import Tracer


class ReportTest(unittest.TestCase):
    def test_report_contains_summary_and_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = RunStore(root / "runs.db")
            state = store.create("fix the bug", root / "ws", "test-model")
            state.status = "done"
            state.final = "Tests pass."
            state.step = 2
            store.save(state)

            tracer = Tracer(root / "trace.jsonl")
            tracer.emit("llm", state.run_id, 1, tokens_in=100, tokens_out=10, cost_usd=0.001)
            tracer.emit("tool", state.run_id, 1, tool="read_file", ok=True, duration_ms=3)

            out = render_report(state.run_id, tracer, store, root / "report.html")
            html = out.read_text(encoding="utf-8")
            store.close()

        self.assertIn("<!doctype html>", html.lower())
        self.assertIn(state.run_id, html)
        self.assertIn("read_file", html)
        self.assertIn("Tests pass.", html)
