"""A small MCP server over stdio.

Protocol: JSON-RPC 2.0, one JSON object per line on stdin/stdout. Only the
tools capability is implemented:

    initialize -> tools/list -> tools/call

Run the demo chain dataset with:

    python -m harness.mcp.server --data examples/chain_data/alerts.json
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

PROTOCOL_VERSION = "2024-11-05"


@dataclass
class MCPTool:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]
    read_only: bool = True


class MCPServer:
    def __init__(self, name: str = "agent-harness-lab", version: str = "0.5.0") -> None:
        self.name = name
        self.version = version
        self.tools: dict[str, MCPTool] = {}

    def add_tool(
        self,
        name: str,
        description: str,
        schema: dict[str, Any],
        handler: Callable[[dict[str, Any]], str],
        read_only: bool = True,
    ) -> None:
        self.tools[name] = MCPTool(name, description, schema, handler, read_only)

    # -- request handling ------------------------------------------------- #
    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}

        if request_id is None:
            # Notification: initialized / cancelled / progress. Nothing to do.
            return None

        if method == "initialize":
            return self._result(
                request_id,
                {
                    "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )

        if method == "ping":
            return self._result(request_id, {})

        if method == "tools/list":
            return self._result(
                request_id,
                {
                    "tools": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "inputSchema": tool.schema,
                            "annotations": {"readOnlyHint": tool.read_only},
                        }
                        for tool in self.tools.values()
                    ]
                },
            )

        if method == "tools/call":
            name = params.get("name")
            tool = self.tools.get(name)
            if tool is None:
                return self._error(request_id, -32602, f"unknown tool: {name}")
            try:
                text = tool.handler(params.get("arguments") or {})
                return self._result(
                    request_id,
                    {"content": [{"type": "text", "text": text}], "isError": False},
                )
            except Exception as exc:  # noqa: BLE001 - report to the client
                return self._result(
                    request_id,
                    {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True},
                )

        return self._error(request_id, -32601, f"method not found: {method}")

    @staticmethod
    def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    # -- loop ------------------------------------------------------------- #
    def run(self, stdin=None, stdout=None) -> None:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                response = self._error(None, -32700, "parse error")
            else:
                response = self.handle(message)
            if response is not None:
                stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harness.mcp.server")
    parser.add_argument("--data", required=True, help="path to the chain dataset JSON")
    parser.add_argument("--name", default="chain-data")
    args = parser.parse_args(argv)

    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    from .chain import build_chain_tools, load_dataset

    dataset = load_dataset(Path(args.data))
    server = MCPServer(name=args.name)
    for spec in build_chain_tools(dataset):
        server.add_tool(**spec)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
