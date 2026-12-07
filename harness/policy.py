"""Permission policy and audit log.

The policy answers one question: may this tool call run, and if so does a human
need to approve it? It is deliberately a separate layer from the tools so that
the rule "writes and commands need approval" can be tested and changed without
touching tool code.
"""
from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .tools import ALLOWED_MODULES, Tool, ToolError, parse_command, safe_path
from .types import Decision, now_iso

DEFAULT_DENY_PATTERNS = (
    ".git/*",
    ".git/**",
    ".env",
    "**/.env",
    "*.pem",
    "*.key",
    "**/id_rsa*",
    ".harness/*",
)


@dataclass
class PolicyConfig:
    workspace: Path
    mode: str = "ask"  # ask | auto | deny
    allowed_tools: tuple[str, ...] | None = None
    deny_patterns: tuple[str, ...] = DEFAULT_DENY_PATTERNS
    deny_write_patterns: tuple[str, ...] = ()
    # Exec tools may only run `python -m <module>`. These are module names, not
    # command prefixes: the check is structural (tools.parse_command), so no
    # string can smuggle extra commands past it.
    allowed_modules: tuple[str, ...] = ALLOWED_MODULES


class AuditLog:
    """Append-only JSONL record of every tool decision and outcome."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: dict[str, Any]) -> None:
        record = {"ts": now_iso(), **record}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


class Policy:
    def __init__(
        self,
        config: PolicyConfig,
        approver: Callable[[str], bool] | None = None,
    ) -> None:
        self.config = config
        self.approver = approver
        self.events: list[dict[str, Any]] = []

    # -- decisions -------------------------------------------------------- #
    def decide(self, tool: Tool, args: dict[str, Any]) -> Decision:
        if self.config.allowed_tools is not None and tool.name not in self.config.allowed_tools:
            return Decision("deny", f"tool {tool.name!r} is not in the allowed_tools list")

        path_arg = args.get("path")
        if isinstance(path_arg, str) and path_arg:
            try:
                resolved = safe_path(self.config.workspace, path_arg)
            except ToolError as exc:
                return Decision("deny", f"{exc.code}: {exc.message}")
            rel = resolved.relative_to(self.config.workspace.resolve()).as_posix()
            for pattern in self.config.deny_patterns:
                if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(resolved.name, pattern):
                    return Decision("deny", f"path {rel!r} matches denied pattern {pattern!r}")
            if tool.risk in ("write", "exec"):
                for pattern in self.config.deny_write_patterns:
                    if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(resolved.name, pattern):
                        return Decision(
                            "deny",
                            f"writing {rel!r} is blocked by deny_write_patterns ({pattern!r}); "
                            "fix the source, not the test",
                        )

        if tool.risk == "exec":
            command = str(args.get("command", "python -m unittest discover -s tests -q"))
            try:
                parse_command(command, self.config.allowed_modules)
            except ToolError as exc:
                # Same parser the exec tool uses, so the verdict here and the
                # behaviour there cannot drift apart.
                return Decision("deny", exc.message)

        if tool.risk in ("write", "exec"):
            if self.config.mode == "auto":
                return Decision("allow", f"{tool.risk} auto-approved by mode=auto")
            if self.config.mode == "deny":
                return Decision("deny", f"{tool.risk} denied by mode=deny")
            return Decision("approval", f"{tool.risk} operation requires human approval")

        return Decision("allow", "read-only operation")

    def request_approval(self, tool: Tool, args: dict[str, Any], reason: str) -> bool:
        prompt = (
            f"Approve {tool.name}? risk={tool.risk}\n"
            f"  args: {json.dumps(args, ensure_ascii=False)[:500]}\n"
            f"  reason: {reason}"
        )
        if self.approver is None:
            return False
        return bool(self.approver(prompt))

    def record(self, run_id: str, step: int, tool: str, decision: Decision, detail: str = "") -> None:
        """Keep an in-memory decision log. The durable audit record is written
        by the loop once the outcome is known, so a call produces exactly one
        audit line (decision + result), not two."""
        self.events.append(
            {
                "run_id": run_id,
                "step": step,
                "tool": tool,
                "decision": decision.level,
                "reason": decision.reason,
                "detail": detail,
            }
        )
