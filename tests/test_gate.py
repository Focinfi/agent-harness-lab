import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.eval import check_gate, format_summary, write_github_summary

REPORT = {
    "models": {
        "oracle": {
            "pass@1": 1.0,
            "pass@k": 1.0,
            "runs": 3,
            "avg_steps": 6.0,
            "avg_tokens": 2000.0,
            "total_cost_usd": 0.0,
        },
        "blind": {
            "pass@1": 0.0,
            "pass@k": 0.0,
            "runs": 3,
            "avg_steps": 2.0,
            "avg_tokens": 300.0,
            "total_cost_usd": 0.01,
        },
    }
}


class GateTest(unittest.TestCase):
    def test_pass(self):
        result = check_gate(REPORT, "oracle", min_accuracy=1.0, max_cost_usd=0.01)
        self.assertTrue(result.passed)
        self.assertEqual(result.reasons, [])

    def test_accuracy_failure(self):
        result = check_gate(REPORT, "blind", min_accuracy=0.9)
        self.assertFalse(result.passed)
        self.assertIn("accuracy", result.reasons[0])

    def test_cost_failure(self):
        result = check_gate(REPORT, "blind", min_accuracy=0.0, max_cost_usd=0.001)
        self.assertFalse(result.passed)
        self.assertTrue(any("cost" in reason for reason in result.reasons))

    def test_missing_model(self):
        result = check_gate(REPORT, "nope")
        self.assertFalse(result.passed)
        self.assertIn("not in the report", result.reasons[0])

    def test_summary_markdown(self):
        gate = check_gate(REPORT, "oracle", min_accuracy=1.0)
        text = format_summary(REPORT, gate)
        self.assertIn("| oracle | 1.00 |", text)
        self.assertIn("Gate oracle: PASS", text)

    def test_github_summary_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(path)}):
                written = write_github_summary("hello\n")
                write_github_summary("world\n")
            self.assertEqual(written, path)
            self.assertEqual(path.read_text(encoding="utf-8"), "hello\nworld\n")

    def test_no_summary_without_env(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(write_github_summary("x"))


if __name__ == "__main__":
    unittest.main()
