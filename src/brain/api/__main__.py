"""Entry point: ``python -m brain.api`` serves the app with uvicorn.

uvicorn's own proxy-header handling is off (``proxy_headers=False``, no ``forwarded_allow_ips``,
whatever ``FORWARDED_ALLOW_IPS`` says): it would rewrite the request's client from
``X-Forwarded-For`` before the app sees it, so a header could choose the rate-limit key. The app's
``BRAIN_API_TRUSTED_PROXIES`` (``brain.core.trusted_proxy_policy``) is the only trusted-proxy
setting (M12-10)."""

from __future__ import annotations

from typing import Any

import uvicorn

import brain.core.h11_patterns  # noqa: F401
from brain.api.app import create_app
from brain.config import Settings
from brain.core.caller_tokens import CallerTokenAuthenticator
from brain.core.http_reads import LISTENER
from brain.core.log import configure


def server_options(settings: Settings) -> dict[str, Any]:
    """The keyword arguments of ``uvicorn.run``/``uvicorn.Config`` for this service."""
    # log_config=None keeps our JSON logging; access_log=False because the app logs requests itself
    # (with the request id). uvicorn writes nothing to disk.
    return {
        "host": settings.http_host,
        "port": settings.http_port,
        "log_config": None,
        "access_log": False,
        "proxy_headers": False,
        "forwarded_allow_ips": "",
        **LISTENER,
    }


def main() -> None:
    settings = Settings()
    configure(settings)
    app = create_app(settings, authenticator=CallerTokenAuthenticator(settings))
    uvicorn.run(app, **server_options(settings))


if __name__ == "__main__":
    main()
