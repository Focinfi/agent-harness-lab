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
        # TODO: when decision.level == "allow", tool.name == "write_file"
        # and the UTF-8 content is larger than max_bytes, return a deny.
        return decision
