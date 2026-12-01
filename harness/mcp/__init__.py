"""Minimal MCP (Model Context Protocol) client and server.

The harness only implements the tools capability, over stdio with
newline-delimited JSON-RPC 2.0. That is enough to plug a real read-only system
into the agent loop without pulling in the official SDK.
"""

from .client import MCPClient, MCPError, register_mcp_tools

__all__ = ["MCPClient", "MCPError", "register_mcp_tools"]
