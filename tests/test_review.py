import json
import tempfile
import unittest
from pathlib import Path

from harness.investigate import DEFAULT_DATA, run_investigation
from harness.review import ReviewQueue, roi
from harness.scripted import ScriptedModel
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


class ReviewQueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = ReviewQueue(self.root / "review.db")
        self.pending = self.root / "cases" / "pending" / "a.json"
        self.final = self.root / "cases" / "a.json"
        self.pending.parent.mkdir(parents=True)
        self.pending.write_text(json.dumps(CASE), encoding="utf-8")

    def tearDown(self):
        self.queue.close()
        self.tmp.cleanup()

    def test_enqueue_and_metrics(self):
        item_id = self.queue.enqueue(CASE, "run-1", self.pending, self.final, cost_usd=0.005, steps=4)
        metrics = self.queue.metrics()
        self.assertEqual(metrics["pending"], 1)
        self.assertEqual(metrics["approval_rate"], 0.0)
        self.assertEqual(len(self.queue.list("pending")), 1)
        self.assertTrue(item_id.startswith("case-"))

    def test_approve_writes_final_and_removes_pending(self):
        item_id = self.queue.enqueue(CASE, "run-1", self.pending, self.final, cost_usd=0.005, steps=4)
        item = self.queue.decide(item_id, "approve", reviewer="alice", note="looks right")
        self.assertEqual(item.status, "approved")
        self.assertTrue(self.final.exists())
        self.assertFalse(self.pending.exists())
        payload = json.loads(self.final.read_text(encoding="utf-8"))
        self.assertEqual(payload["review"]["reviewer"], "alice")
        self.assertEqual(self.queue.metrics()["approval_rate"], 1.0)

    def test_reject_keeps_case_for_audit(self):
        item_id = self.queue.enqueue(CASE, "run-1", self.pending, self.final, cost_usd=0.005, steps=4)
        item = self.queue.decide(item_id, "reject", reviewer="bob", note="counterparty was cleared")
        self.assertEqual(item.status, "rejected")
        self.assertFalse(self.final.exists())
        self.assertTrue(self.pending.exists())
        payload = json.loads(self.pending.read_text(encoding="utf-8"))
        self.assertEqual(payload["review"]["note"], "counterparty was cleared")

    def test_decide_twice_is_rejected(self):
        item_id = self.queue.enqueue(CASE, "run-1", self.pending, self.final)
        self.queue.decide(item_id, "approve")
        with self.assertRaises(ValueError):
            self.queue.decide(item_id, "reject")


class RoiTest(unittest.TestCase):
    def test_roi_math(self):
        result = roi(
            {"avg_agent_cost_usd": 0.005, "approval_rate": 1.0, "median_review_minutes": 0.0},
            manual_minutes=25,
            review_minutes=5,
            hourly_rate_cny=300,
            usd_cny=7.2,
            monthly_volume=1000,
        )
        self.assertAlmostEqual(result["manual_cost_cny"], 125.0, places=2)
        self.assertAlmostEqual(result["agent_cost_cny"], 0.036, places=2)
        self.assertAlmostEqual(result["review_cost_cny"], 25.0, places=2)
        self.assertAlmostEqual(result["net_saving_per_case_cny"], 99.96, places=2)
        self.assertAlmostEqual(result["monthly_saving_cny"], 99960.0, places=2)


class InvestigationQueueTest(unittest.TestCase):
    def test_escalation_waits_for_human_review(self):
        def plan(index, messages):
            if index == 0:
                return None, [ToolCall(id="c1", name="mcp_get_alert", arguments={"alert_id": "alert_001"})]
            return None, [ToolCall(id="c2", name="submit_case", arguments=CASE)]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = run_investigation(
                alert_id="alert_001",
                llm=ScriptedModel(plan, name="scripted:investigator"),
                root=root,
                data_path=DEFAULT_DATA,
                mode="auto",
                max_steps=5,
                review_mode="queue",
            )
            self.assertEqual(result.status, "done")
            pending = root / "alerts" / "alert_001" / "cases" / "pending" / "alert_001.json"
            final = root / "alerts" / "alert_001" / "cases" / "alert_001.json"
            self.assertTrue(pending.exists())
            self.assertFalse(final.exists())

            queue = ReviewQueue(root / "review.db")
            try:
                item = queue.get(result.review_id)
                self.assertEqual(item.status, "pending")
                queue.decide(result.review_id, "approve", reviewer="alice")
            finally:
                queue.close()
            self.assertTrue(final.exists())
            self.assertFalse(pending.exists())


if __name__ == "__main__":
    unittest.main()
