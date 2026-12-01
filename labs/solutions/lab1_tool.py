from __future__ import annotations

from typing import Any

from harness.tools import Tool, ToolContext, ToolError, safe_path


def build_count_lines_tool() -> Tool:
    def handler(args: dict[str, Any], ctx: ToolContext) -> str:
        path = safe_path(ctx.workspace, args["path"])
        if not path.is_file():
            raise ToolError("not_found", f"file not found: {args['path']}")
        text = path.read_text(encoding="utf-8", errors="replace")
        return f"{len(text.splitlines())} lines"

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
