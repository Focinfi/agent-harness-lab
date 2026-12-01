import json
import tempfile
import unittest
from pathlib import Path

from harness.investigate import DEFAULT_DATA, build_submit_case_tool, run_investigation
from harness.scripted import ScriptedModel
from harness.tools import ToolContext, ToolRegistry
from harness.types import ToolCall

CASE = {
    "alert_id": "alert_001",
    "decision": "escalate",
    "severity": "high",
    "evidence": [
        {"source": "transaction", "ref": "0x8f3a1c", "note": "125,000 USDT to a new wallet"},
        {"source": "alert", "ref": "alert_001", "note": "large_transfer rule fired"},
    ],
    "rationale": "Large transfer to a newly created high-risk wallet with rapid pass-through.",
    "confidence": 0.9,
}


class SubmitCaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        self.tool = build_submit_case_tool(self.workspace / "cases", "alert_001")
        self.registry = ToolRegistry([self.tool])
        self.ctx = ToolContext(workspace=self.workspace)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, arguments):
        return self.registry.call(
            ToolCall(id="c1", name="submit_case", arguments=arguments), self.ctx
        )

    def test_valid_case_is_written(self):
        result = self.call(CASE)
        self.assertTrue(result.ok)
        path = self.workspace / "cases" / "alert_001.json"
        self.assertTrue(path.exists())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["decision"], "escalate")

    def test_wrong_alert_is_rejected(self):
        bad = dict(CASE, alert_id="alert_999")
        result = self.call(bad)
        self.assertFalse(result.ok)

    def test_insufficient_evidence_is_rejected(self):
        bad = dict(CASE, evidence=CASE["evidence"][:1])
        result = self.call(bad)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "invalid_arguments")


class InvestigationLoopTest(unittest.TestCase):
    def test_scripted_investigation_uses_mcp_and_submits(self):
        def plan(index, messages):
            if index == 0:
                return None, [ToolCall(id="c1", name="mcp_get_alert", arguments={"alert_id": "alert_001"})]
            return None, [ToolCall(id="c2", name="submit_case", arguments=CASE)]

        with tempfile.TemporaryDirectory() as tmp:
            result = run_investigation(
                alert_id="alert_001",
                llm=ScriptedModel(plan, name="scripted:investigator"),
                root=Path(tmp),
                data_path=DEFAULT_DATA,
                mode="auto",
                max_steps=5,
            )
            case_path = Path(tmp) / "alerts" / "alert_001" / "cases" / "alert_001.json"
            self.assertTrue(case_path.exists())
        self.assertEqual(result.status, "done")
        self.assertEqual(result.case["decision"], "escalate")
        self.assertEqual(result.steps, 2)
        self.assertEqual(result.evidence_count, 2)


if __name__ == "__main__":
    unittest.main()
