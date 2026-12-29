"""Entry point: ``python -m brain.operations`` serves the operator app with uvicorn.

It listens on ``BRAIN_OPERATOR_HTTP_HOST`` (default ``127.0.0.1``) and ``BRAIN_OPERATOR_HTTP_PORT``
(default 8081), never the caller-facing port. No authenticator for scrapes is passed: the callers'
token file (M10-19) is read by ``python -m brain.api`` and the MCP server alone, so every scrape is
401 until a deployment supplies one (an owner decision). The listener has no limit before
authentication, so it stays on loopback until M12-11's network policy is in place. uvicorn's
proxy-header handling is off; nothing here reads a forwarded address.
"""

from __future__ import annotations

from typing import Any

import uvicorn

import brain.core.h11_patterns  # noqa: F401
from brain.config import Settings
from brain.core.http_reads import LISTENER
from brain.core.log import configure
from brain.operations.app import create_operator_app


def server_options(settings: Settings) -> dict[str, Any]:
    """The keyword arguments of ``uvicorn.run`` for the operator app."""
    # log_config=None keeps our JSON logging; access_log=False because the app logs requests itself.
    return {
        "host": settings.operator_http_host,
        "port": settings.operator_http_port,
        "log_config": None,
        "access_log": False,
        "proxy_headers": False,
        "forwarded_allow_ips": "",
        **LISTENER,
    }


def main() -> None:
    settings = Settings()
    configure(settings)
    uvicorn.run(create_operator_app(settings), **server_options(settings))


if __name__ == "__main__":
    main()
