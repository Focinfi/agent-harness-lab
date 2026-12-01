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
            content = str(args.get("content", ""))
            if len(content.encode("utf-8")) > self.max_bytes:
                return Decision(
                    "deny",
                    f"write_file content exceeds {self.max_bytes} bytes",
                )
        return decision
