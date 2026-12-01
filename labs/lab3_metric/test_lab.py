import json
import tempfile
import unittest
from pathlib import Path

from harness.review import ReviewQueue
from labs.lab3_metric.exercise import rejection_reasons

CASE = {
    "alert_id": "alert_x",
    "decision": "escalate",
    "severity": "high",
    "evidence": [
        {"source": "tx", "ref": "0x1", "note": "a"},
        {"source": "tx", "ref": "0x2", "note": "b"},
    ],
    "rationale": "A sufficiently long rationale for the case payload.",
    "confidence": 0.8,
}


class RejectionReasonsLabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = ReviewQueue(self.root / "review.db")

    def tearDown(self):
        self.queue.close()
        self.tmp.cleanup()

    def make_item(self, suffix: str):
        pending = self.root / "cases" / "pending" / f"{suffix}.json"
        final = self.root / "cases" / f"{suffix}.json"
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps(CASE), encoding="utf-8")
        return self.queue.enqueue(CASE, "run-1", pending, final)

    def test_counts_reasons(self):
        a = self.make_item("a")
        b = self.make_item("b")
        c = self.make_item("c")
        self.make_item("pending")
        self.queue.decide(a, "reject", note="duplicate")
        self.queue.decide(b, "reject", note="duplicate")
        self.queue.decide(c, "reject", note="false positive")
        reasons = rejection_reasons(self.queue)
        self.assertEqual(reasons["duplicate"], 2)
        self.assertEqual(reasons["false positive"], 1)

    def test_empty_note(self):
        item = self.make_item("d")
        self.queue.decide(item, "reject", note="")
        self.assertEqual(rejection_reasons(self.queue)["(no note)"], 1)


if __name__ == "__main__":
    unittest.main()
