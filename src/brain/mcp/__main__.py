"""Entry point: ``python -m brain.mcp`` serves the MCP server with uvicorn.

It listens on ``BRAIN_HTTP_HOST`` and ``BRAIN_HTTP_PORT`` with the options of the read API's
process (``brain.api.__main__.server_options``). It is a process of its own, with a connection
pool, rate limits and bounds of its own."""

from __future__ import annotations

from typing import Final

import uvicorn

import brain.core.h11_patterns  # noqa: F401
from brain.api.__main__ import server_options
from brain.config import Settings
from brain.core.caller_tokens import CallerTokenAuthenticator
from brain.core.log import configure
from brain.mcp.server import create_mcp_app

BACKLOG: Final = 64
"""The connections that the system holds until the process takes them, and as many are taken in one
round of the event loop. With uvicorn's 2048 clients that open a connection and leave at once stop
the server, its health routes included (``docs/work/M13-37.md``, the amendment). With 16 some of 60
clients that come at once would wait a second, until their systems try again."""


def main() -> None:
    settings = Settings()
    configure(settings)
    app = create_mcp_app(settings, authenticator=CallerTokenAuthenticator(settings))
    uvicorn.run(app, **server_options(settings), backlog=BACKLOG)


if __name__ == "__main__":
    main()
