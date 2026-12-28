"""The calculator as an MCP server over stdio, for runs (VOX-TLS-014). No network, no file, no state.

    python -m app.local.connectors.servers.calc_server
"""
from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.local.tools import calc


def build() -> MCPServer:
    server = MCPServer("voxscribe-calculator", log_level="WARNING")

    @server.tool()
    def evaluate(expression: Annotated[str, Field(min_length=1, max_length=calc.MAX_CHARS)]
                 ) -> dict[str, Any]:
        """Work out an arithmetic expression."""
        try:
            found = calc.evaluate(expression)
        except calc.CalcError as exc:
            raise ToolError(exc.code) from None
        return {"value": found.value, "answer": found.answer}

    return server


if __name__ == "__main__":
    build().run("stdio")
