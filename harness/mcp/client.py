"""MCP client over stdio.

One subprocess, newline-delimited JSON-RPC 2.0, a reader thread and a request
queue. The client exposes list_tools / call_tool and can register every remote
tool into the harness ToolRegistry.

Why a subprocess and not an in-process call? Because that is the actual MCP
contract: the server may be written in another language, run in a container, or
be a remote bridge. Testing the real transport now avoids a rewrite later.
"""
from __future__ import annotations

import json
import os
import queue
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..tools import Tool, ToolError, ToolRegistry

PROTOCOL_VERSION = "2024-11-05"


class MCPError(Exception):
    pass


def command_from_string(command: str) -> list[str]:
    parts = shlex.split(command, posix=True)
    if not parts:
        raise MCPError("empty MCP server command")
    if parts[0] in ("python", "python3", "py"):
        parts[0] = sys.executable
    return parts


class MCPClient:
    def __init__(
        self,
        command: list[str] | str,
        cwd: Path | str | None = None,
        env: dict[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        self.command = command_from_string(command) if isinstance(command, str) else list(command)
        self.cwd = str(cwd) if cwd else None
        self.env = {**os.environ, **(env or {})}
        self.timeout_s = timeout_s
        self.proc: subprocess.Popen | None = None
        self.server_info: dict[str, Any] = {}
        self.protocol_version = PROTOCOL_VERSION
        self._queue: queue.Queue = queue.Queue()
        self._stderr: list[str] = []
        self._lock = threading.Lock()
        self._next_id = 0

    # -- lifecycle -------------------------------------------------------- #
    def __enter__(self) -> "MCPClient":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def start(self) -> None:
        if self.proc is not None:
            return
        self.proc = subprocess.Popen(
            self.command,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        try:
            self.initialize()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=3)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
        self.proc = None

    # -- transport -------------------------------------------------------- #
    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") is None:
                continue
            self._queue.put(message)
        self._queue.put(None)

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            self._stderr.append(line.rstrip())
            if len(self._stderr) > 30:
                self._stderr.pop(0)

    def _stderr_tail(self) -> str:
        return "\n".join(self._stderr[-8:])

    def _send(self, message: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise MCPError("MCP client is not started")
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        deadline = time.time() + self.timeout_s
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise MCPError(f"MCP request timed out after {self.timeout_s}s: {method}")
            try:
                message = self._queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise MCPError(f"MCP request timed out after {self.timeout_s}s: {method}") from exc
            if message is None:
                raise MCPError(f"MCP server exited unexpectedly. stderr:\n{self._stderr_tail()}")
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"] or {}
                raise MCPError(f"MCP error {error.get('code')}: {error.get('message')}")
            return message.get("result") or {}

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    # -- protocol --------------------------------------------------------- #
    def initialize(self) -> dict[str, Any]:
        result = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "agent-harness-lab", "version": "0.5.0"},
            },
        )
        self.server_info = result.get("serverInfo") or {}
        self.protocol_version = result.get("protocolVersion") or PROTOCOL_VERSION
        self._notify("notifications/initialized", {})
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            result = self._request("tools/list", params)
            tools.extend(result.get("tools") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        content = result.get("content") or []
        text = "\n".join(str(item.get("text", "")) for item in content if item.get("type") == "text")
        if result.get("isError"):
            raise MCPError(text or f"MCP tool failed: {name}")
        return text


def register_mcp_tools(
    registry: ToolRegistry,
    client: MCPClient,
    prefix: str = "mcp",
) -> list[str]:
    """Expose every MCP tool as a harness tool. Returns the registered names."""
    added: list[str] = []
    for spec in client.list_tools():
        remote_name = spec["name"]
        local_name = f"{prefix}_{remote_name}" if prefix else remote_name
        annotations = spec.get("annotations") or {}
        read_only = bool(annotations.get("readOnlyHint", True))
        schema = spec.get("inputSchema") or {"type": "object", "properties": {}}

        def handler(arguments: dict[str, Any], _ctx, _remote=remote_name) -> str:
            try:
                return client.call_tool(_remote, arguments)
            except MCPError as exc:
                raise ToolError("mcp_error", str(exc)) from exc

        registry.register(
            Tool(
                name=local_name,
                description=f"[MCP] {spec.get('description') or remote_name}",
                parameters=schema,
                handler=handler,
                risk="read" if read_only else "write",
            )
        )
        added.append(local_name)
    return added
