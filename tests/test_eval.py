import tempfile
import unittest
from pathlib import Path

from harness.eval import default_tasks, run_eval


class EvalTest(unittest.TestCase):
    def test_oracle_passes_and_lazy_fails(self):
        tasks = default_tasks()[:1]
        with tempfile.TemporaryDirectory() as tmp:
            report = run_eval(
                Path(tmp),
                k=1,
                tasks=tasks,
                models={
                    "oracle": __import__("harness.eval", fromlist=["oracle_factory"]).oracle_factory,
                    "lazy": __import__("harness.eval", fromlist=["lazy_factory"]).lazy_factory,
                },
            )
        self.assertEqual(report["models"]["oracle"]["pass@1"], 1.0)
        self.assertEqual(report["models"]["lazy"]["pass@1"], 0.0)
        self.assertTrue(report["models"]["lazy"]["failures"])
