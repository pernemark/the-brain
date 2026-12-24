"""Entry point: ``python -m brain.mcp`` serves the MCP server with uvicorn.

It listens on ``BRAIN_HTTP_HOST`` and ``BRAIN_HTTP_PORT`` with the options of the read API's
process (``brain.api.__main__.server_options``). It is a process of its own, with a connection
pool, rate limits and bounds of its own."""

from __future__ import annotations

import uvicorn

from brain.api.__main__ import server_options
from brain.config import Settings
from brain.core.log import configure
from brain.mcp.server import create_mcp_app


def main() -> None:
    settings = Settings()
    configure(settings)
    uvicorn.run(create_mcp_app(settings), **server_options(settings), ws="none")


if __name__ == "__main__":
    main()
