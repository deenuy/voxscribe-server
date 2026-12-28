"""The weather as an MCP server over stdio (VOX-TLS-015). It writes nothing to a log.

    VOXSCRIBE_WEATHER_PROVIDER=open-meteo python -m app.local.connectors.servers.weather_server
"""
from __future__ import annotations

import os
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.local.tools import weather

PROVIDER_VAR = "VOXSCRIBE_WEATHER_PROVIDER"


def build(provider: weather.WeatherProvider) -> MCPServer:
    server = MCPServer("voxscribe-weather", log_level="WARNING")

    @server.tool()
    async def forecast(place: Annotated[str, Field(min_length=1, max_length=100)],
                       period: Literal["today", "tomorrow", "week"]) -> dict[str, Any]:
        """The weather for a named place."""
        try:
            return await weather.report(provider, place, period)
        except weather.WeatherError as exc:
            raise ToolError(str(exc)) from None

    return server


def main() -> int:
    chosen = weather.PROVIDERS.get(os.environ.get(PROVIDER_VAR, "").strip().lower())
    if chosen is None:
        return 2
    build(chosen()).run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
