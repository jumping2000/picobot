"""Wrapper retrocompatibile attorno a `mcp_registry` (usato dai test legacy).

`PicoBotService` usa direttamente `McpRegistry` (supervisore con health-check, retry e reload).
"""
from pathlib import Path

from agno.tools.mcp import MCPTools

from .mcp_registry import _close_tool, connect_once


async def load_mcp_tools(path: Path) -> list[MCPTools]:
    """Connette i server MCP in modalita' one-shot; quelli che falliscono vengono saltati."""
    return await connect_once(path, mcp_cls=MCPTools)


async def close_mcp_tools(tools: list[MCPTools]) -> None:
    for t in tools:
        await _close_tool(t)
