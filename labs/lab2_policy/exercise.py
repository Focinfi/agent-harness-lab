"""Lab 2: deny oversized write_file calls."""
from __future__ import annotations

from typing import Any

from harness.policy import Policy, PolicyConfig
from harness.tools import Tool
from harness.types import Decision


class SizeLimitedPolicy(Policy):
    def __init__(self, config: PolicyConfig, max_bytes: int = 1024) -> None:
        super().__init__(config)
        self.max_bytes = max_bytes

    def decide(self, tool: Tool, args: dict[str, Any]) -> Decision:
        decision = super().decide(tool, args)       
        if decision.level == "allow" and tool.name == "write_file":
            content = args.get("content", "")
            if isinstance(content, str) and len(content.encode("utf-8")) > self.max_bytes:
                reason = (
                    f"write_file content is {len(content.encode('utf-8'))} bytes, "
                    f"limit is {self.max_bytes}; split the change into smaller edits"
                )
                return Decision(level="deny", reason=reason)        
        return decision
