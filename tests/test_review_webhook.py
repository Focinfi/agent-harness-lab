import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from harness.review import ReviewQueue
from harness.review_webhook import create_server

CASE = {
    "alert_id": "alert_a",
    "decision": "escalate",
    "severity": "high",
    "evidence": [
        {"source": "transaction", "ref": "0x1", "note": "large transfer"},
        {"source": "alert", "ref": "alert_a", "note": "rule fired"},
    ],
    "rationale": "Large transfer to a new high-risk wallet with rapid pass-through.",
    "confidence": 0.9,
}


def request(base, method, path, payload=None, token=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


class ReviewWebhookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.queue = ReviewQueue(self.root / "review.db")
        self.server = create_server(
            self.root / "review.db",
            token="secret",
            feishu_token="ft-token",
            host="127.0.0.1",
            port=0,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.queue.close()
        self.tmp.cleanup()

    def make_item(self, alert="alert_a"):
        case = dict(CASE, alert_id=alert)
        pending = self.root / "cases" / "pending" / f"{alert}.json"
        final = self.root / "cases" / f"{alert}.json"
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps(case), encoding="utf-8")
        item_id = self.queue.enqueue(case, "run-1", pending, final, cost_usd=0.005, steps=4)
        return item_id, pending, final

    def test_health_needs_no_token(self):
        status, body = request(self.base, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

    def test_metrics_requires_token(self):
        status, _ = request(self.base, "GET", "/metrics")
        self.assertEqual(status, 401)
        status, body = request(self.base, "GET", "/metrics", token="secret")
        self.assertEqual(status, 200)
        self.assertIn("pending", body)

    def test_queue_lists_pending(self):
        self.make_item("alert_q1")
        self.make_item("alert_q2")
        status, body = request(self.base, "GET", "/queue?status=pending", token="secret")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["items"]), 2)

    def test_decide_requires_token(self):
        item_id, _, _ = self.make_item()
        status, _ = request(self.base, "POST", "/decide", {"id": item_id, "action": "approve"})
        self.assertEqual(status, 401)

    def test_decide_approves_and_writes_final(self):
        item_id, pending, final = self.make_item()
        status, body = request(
            self.base,
            "POST",
            "/decide",
            {"id": item_id, "action": "approve", "reviewer": "alice", "note": "ok"},
            token="secret",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["item"]["status"], "approved")
        self.assertTrue(final.exists())
        self.assertFalse(pending.exists())

    def test_second_decision_conflicts(self):
        item_id, _, _ = self.make_item()
        request(self.base, "POST", "/decide", {"id": item_id, "action": "approve"}, token="secret")
        status, _ = request(
            self.base, "POST", "/decide", {"id": item_id, "action": "reject"}, token="secret"
        )
        self.assertEqual(status, 409)

    def test_item_detail_includes_case(self):
        item_id, _, _ = self.make_item()
        status, body = request(self.base, "GET", f"/items/{item_id}", token="secret")
        self.assertEqual(status, 200)
        self.assertEqual(body["case"]["alert_id"], "alert_a")

    def test_feishu_url_verification(self):
        status, body = request(
            self.base,
            "POST",
            "/webhooks/feishu",
            {"type": "url_verification", "challenge": "abc123", "token": "ft-token"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["challenge"], "abc123")

    def test_feishu_card_action_approves(self):
        item_id, _, final = self.make_item("alert_feishu")
        status, body = request(
            self.base,
            "POST",
            "/webhooks/feishu",
            {
                "token": "ft-token",
                "operator": {"open_id": "ou_123"},
                "action": {"value": {"item_id": item_id, "action": "approve", "note": "card"}},
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "approved")
        self.assertTrue(final.exists())

    def test_feishu_bad_token_rejected(self):
        status, _ = request(
            self.base,
            "POST",
            "/webhooks/feishu",
            {"type": "url_verification", "challenge": "x", "token": "wrong"},
        )
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
