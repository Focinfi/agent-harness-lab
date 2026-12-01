"""HTTP webhook for the human review queue.

This is the bridge to a real ticketing or approval system. The CLI remains the
fallback; the webhook lets a chat card (Feishu / Slack / Jira automation) call
the same decide() path.

Endpoints:

    GET  /health
    GET  /metrics                 (bearer token)
    GET  /queue?status=pending    (bearer token)
    GET  /items/<id>              (bearer token)
    POST /decide                  (bearer token)
    POST /webhooks/feishu         (feishu token, optional)

The Feishu endpoint handles both the URL verification challenge and a card
action callback. Exact payloads differ between Feishu versions; the adapter is
deliberately small and explicit.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .review import ReviewQueue


def _summary(item) -> dict[str, Any]:
    return {
        "id": item.id,
        "alert_id": item.alert_id,
        "decision": item.decision,
        "severity": item.severity,
        "status": item.status,
        "created_at": item.created_at,
        "decided_at": item.decided_at,
        "reviewer": item.reviewer,
        "cost_usd": item.cost_usd,
        "steps": item.steps,
    }


def make_handler(queue_path: Path, token: str, feishu_token: str = ""):
    class Handler(BaseHTTPRequestHandler):
        server_version = "harness-review/0.7"

        def log_message(self, *args):  # keep stdout clean
            pass

        # -- helpers ----------------------------------------------------- #
        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            if not token:
                return True
            return self.headers.get("Authorization", "") == f"Bearer {token}"

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _with_queue(self):
            return ReviewQueue(queue_path)

        # -- routes ------------------------------------------------------ #
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send(200, {"ok": True, "service": "harness-review"})
                return
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            if parsed.path == "/metrics":
                queue = self._with_queue()
                try:
                    self._send(200, queue.metrics())
                finally:
                    queue.close()
                return
            if parsed.path == "/queue":
                query = parse_qs(parsed.query)
                status = (query.get("status") or [None])[0]
                queue = self._with_queue()
                try:
                    items = queue.list(status=status, limit=100)
                    self._send(200, {"items": [_summary(item) for item in items]})
                finally:
                    queue.close()
                return
            if parsed.path.startswith("/items/"):
                item_id = parsed.path[len("/items/") :]
                queue = self._with_queue()
                try:
                    item = queue.get(item_id)
                finally:
                    queue.close()
                if item is None:
                    self._send(404, {"error": "not found"})
                else:
                    payload = _summary(item)
                    payload["case"] = item.case
                    self._send(200, payload)
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                body = self._body()
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send(400, {"error": "invalid json"})
                return

            if parsed.path == "/webhooks/feishu":
                self._handle_feishu(body)
                return

            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return

            if parsed.path == "/decide":
                item_id = body.get("id")
                action = body.get("action")
                if not item_id or not action:
                    self._send(400, {"error": "id and action are required"})
                    return
                queue = self._with_queue()
                try:
                    item = queue.decide(
                        item_id,
                        action=action,
                        reviewer=body.get("reviewer", "webhook"),
                        note=body.get("note", ""),
                    )
                    self._send(200, {"ok": True, "item": _summary(item)})
                except KeyError:
                    self._send(404, {"error": "not found"})
                except ValueError as exc:
                    self._send(409, {"error": str(exc)})
                finally:
                    queue.close()
                return

            self._send(404, {"error": "not found"})

        def _handle_feishu(self, body: dict[str, Any]) -> None:
            if feishu_token and body.get("token") != feishu_token:
                self._send(401, {"error": "bad feishu token"})
                return
            if body.get("type") == "url_verification":
                self._send(200, {"challenge": body.get("challenge", "")})
                return
            action = body.get("action") or {}
            value = action.get("value") or {}
            item_id = value.get("item_id")
            decision = value.get("action")
            if not item_id or not decision:
                self._send(400, {"error": "action.value.item_id and action.value.action are required"})
                return
            reviewer = (body.get("operator") or {}).get("open_id") or "feishu"
            queue = self._with_queue()
            try:
                item = queue.decide(
                    item_id,
                    action=decision,
                    reviewer=reviewer,
                    note=value.get("note", ""),
                )
                self._send(200, {"ok": True, "status": item.status})
            except KeyError:
                self._send(404, {"error": "not found"})
            except ValueError as exc:
                self._send(409, {"error": str(exc)})
            finally:
                queue.close()

    return Handler


def create_server(
    queue_path: Path,
    token: str = "",
    feishu_token: str = "",
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    handler = make_handler(Path(queue_path), token, feishu_token)
    return ThreadingHTTPServer((host, port), handler)
