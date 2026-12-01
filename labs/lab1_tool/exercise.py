"""Lab 1: implement a count_lines tool."""
from __future__ import annotations

from typing import Any

from harness.tools import Tool, ToolContext


def build_count_lines_tool() -> Tool:
    def handler(args: dict[str, Any], ctx: ToolContext) -> str:
        # TODO: resolve the path with safe_path, check it is a file,
        # read it and return "<n> lines".
        raise NotImplementedError("implement count_lines")

    return Tool(
        name="count_lines",
        description="Count the number of lines in a text file.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "minLength": 1}},
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=handler,
        risk="read",
    )
