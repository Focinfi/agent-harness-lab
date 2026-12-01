"""Read-only chain-finance tools exposed over MCP.

The dataset is synthetic: accounts, transfers and compliance alerts. The tools
are deliberately read-only; there is no tool that can move money or change an
alert. That is the point: an agent investigating alerts should not be able to
mutate the ledger.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

ToolSpec = dict[str, Any]


def load_dataset(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("accounts", "transactions", "alerts"):
        if key not in data or not isinstance(data[key], list):
            raise ValueError(f"dataset is missing a {key!r} list")
    return data


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _account_index(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in data["accounts"]}


def _tx_index(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["hash"]: item for item in data["transactions"]}


def build_chain_tools(data: dict[str, Any]) -> list[ToolSpec]:
    accounts = _account_index(data)
    transactions = _tx_index(data)

    def list_alerts(args: dict[str, Any]) -> str:
        status = args.get("status")
        severity = args.get("severity")
        limit = int(args.get("limit", 20) or 20)
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        rows = []
        for alert in data["alerts"]:
            if status and alert.get("status") != status:
                continue
            if severity and alert.get("severity") != severity:
                continue
            rows.append(
                {
                    "id": alert["id"],
                    "rule": alert.get("rule"),
                    "severity": alert.get("severity"),
                    "status": alert.get("status"),
                    "account": alert.get("account"),
                    "created_at": alert.get("created_at"),
                    "summary": alert.get("summary"),
                }
            )
        return _json(rows[:limit])

    def get_alert(args: dict[str, Any]) -> str:
        alert_id = args["alert_id"]
        alert = next((item for item in data["alerts"] if item["id"] == alert_id), None)
        if alert is None:
            raise ValueError(f"alert not found: {alert_id}")
        tx = transactions.get(alert.get("tx_hash", ""))
        account = accounts.get(alert.get("account", ""))
        return _json({"alert": alert, "transaction": tx, "account": account})

    def get_transaction(args: dict[str, Any]) -> str:
        tx_hash = args["tx_hash"]
        tx = transactions.get(tx_hash)
        if tx is None:
            raise ValueError(f"transaction not found: {tx_hash}")
        return _json(tx)

    def search_transactions(args: dict[str, Any]) -> str:
        account = args.get("account")
        min_amount = args.get("min_amount")
        limit = int(args.get("limit", 20) or 20)
        rows = []
        for tx in data["transactions"]:
            if account and account not in (tx.get("from"), tx.get("to")):
                continue
            if min_amount is not None and float(tx.get("amount", 0)) < float(min_amount):
                continue
            rows.append(tx)
        rows.sort(key=lambda item: item.get("timestamp", ""), reverse=True)
        return _json(rows[:limit])

    def account_profile(args: dict[str, Any]) -> str:
        account_id = args["account_id"]
        account = accounts.get(account_id)
        if account is None:
            raise ValueError(f"account not found: {account_id}")
        outgoing = [tx for tx in data["transactions"] if tx.get("from") == account_id]
        incoming = [tx for tx in data["transactions"] if tx.get("to") == account_id]
        alerts = [item for item in data["alerts"] if item.get("account") == account_id]
        return _json(
            {
                "account": account,
                "outgoing_count": len(outgoing),
                "incoming_count": len(incoming),
                "outgoing_volume": round(sum(float(tx["amount"]) for tx in outgoing), 2),
                "incoming_volume": round(sum(float(tx["amount"]) for tx in incoming), 2),
                "open_alerts": [item["id"] for item in alerts if item.get("status") == "open"],
                "alerts": alerts,
            }
        )

    return [
        {
            "name": "list_alerts",
            "description": "List compliance alerts, optionally filtered by status or severity.",
            "schema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "closed", "escalated"]},
                    "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            },
            "handler": list_alerts,
            "read_only": True,
        },
        {
            "name": "get_alert",
            "description": "Get one alert with its transaction and account evidence.",
            "schema": {
                "type": "object",
                "properties": {"alert_id": {"type": "string", "minLength": 1}},
                "required": ["alert_id"],
                "additionalProperties": False,
            },
            "handler": get_alert,
            "read_only": True,
        },
        {
            "name": "get_transaction",
            "description": "Get a transaction by hash.",
            "schema": {
                "type": "object",
                "properties": {"tx_hash": {"type": "string", "minLength": 1}},
                "required": ["tx_hash"],
                "additionalProperties": False,
            },
            "handler": get_transaction,
            "read_only": True,
        },
        {
            "name": "search_transactions",
            "description": "Search transfers by account or minimum amount, newest first.",
            "schema": {
                "type": "object",
                "properties": {
                    "account": {"type": "string"},
                    "min_amount": {"type": "number", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            },
            "handler": search_transactions,
            "read_only": True,
        },
        {
            "name": "account_profile",
            "description": "Aggregate an account: volumes, alert history and open alerts.",
            "schema": {
                "type": "object",
                "properties": {"account_id": {"type": "string", "minLength": 1}},
                "required": ["account_id"],
                "additionalProperties": False,
            },
            "handler": account_profile,
            "read_only": True,
        },
    ]
