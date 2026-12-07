import json
import tempfile
import unittest
from pathlib import Path

from harness.telemetry import build_otlp, export_otlp

RECORDS = [
    {"ts": "2026-12-01T10:00:00+00:00", "run_id": "run-x", "step": 0, "kind": "run_start"},
    {
        "ts": "2026-12-01T10:00:01+00:00",
        "run_id": "run-x",
        "step": 1,
        "kind": "llm",
        "duration_ms": 900,
        "tokens_in": 100,
        "tokens_out": 20,
        "cost_usd": 0.0012,
        "tool_calls": 1,
    },
    {
        "ts": "2026-12-01T10:00:01.100000+00:00",
        "run_id": "run-x",
        "step": 1,
        "kind": "tool",
        "tool": "read_file",
        "ok": True,
        "duration_ms": 5,
    },
    {"ts": "2026-12-01T10:00:02+00:00", "run_id": "run-x", "step": 1, "kind": "finish", "status": "done"},
]


class TelemetryTest(unittest.TestCase):
    def test_otlp_shape(self):
        payload = build_otlp("run-x", RECORDS)
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertEqual(len(spans), 3)  # root + llm + tool
        self.assertEqual(len(spans[0]["traceId"]), 32)
        self.assertEqual(len(spans[0]["spanId"]), 16)
        names = [span["name"] for span in spans]
        self.assertIn("agent run", names)
        self.assertIn("llm step 1", names)
        self.assertIn("tool read_file", names)

        llm = next(span for span in spans if span["name"] == "llm step 1")
        attrs = {item["key"]: item["value"] for item in llm["attributes"]}
        self.assertEqual(attrs["tokens_in"]["intValue"], "100")
        self.assertIn("doubleValue", attrs["cost_usd"])

    def test_export_writes_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "otel.json"
            export_otlp("run-x", RECORDS, path)
            payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["resourceSpans"][0]["resource"]["attributes"][0]["key"], "service.name")

    def test_unknown_run_is_empty(self):
        self.assertEqual(build_otlp("missing", RECORDS), {"resourceSpans": []})

    def test_done_run_is_ok(self):
        records = [
            {"ts": "2026-12-01T10:00:00+00:00", "run_id": "run-x", "step": 0, "kind": "run_start"},
            {"ts": "2026-12-01T10:00:02+00:00", "run_id": "run-x", "step": 1, "kind": "finish", "status": "done"},
        ]
        root = build_otlp("run-x", records)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        self.assertEqual(root["status"]["code"], 1)

    def test_unfinished_run_is_an_error(self):
        records = [
            {"ts": "2026-12-01T10:00:00+00:00", "run_id": "run-x", "step": 0, "kind": "run_start"},
            {"ts": "2026-12-01T10:00:02+00:00", "run_id": "run-x", "step": 1, "kind": "finish", "status": "max_steps"},
        ]
        root = build_otlp("run-x", records)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        self.assertEqual(root["status"]["code"], 2)

    def test_run_without_final_status_is_an_error(self):
        records = [{"ts": "2026-12-01T10:00:02+00:00", "run_id": "run-x", "step": 1, "kind": "llm"}]
        root = build_otlp("run-x", records)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        self.assertEqual(root["status"]["code"], 2)