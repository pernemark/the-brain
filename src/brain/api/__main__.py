"""Entry point: ``python -m brain.api`` serves the app with uvicorn."""

from __future__ import annotations

import uvicorn

from brain.api.app import create_app
from brain.config import Settings
from brain.core.log import configure


def main() -> None:
    settings = Settings()
    configure(settings)
    # log_config=None keeps our JSON logging; access_log=False because the app logs requests itself
    # (with the request id). uvicorn writes nothing to disk.
    uvicorn.run(
        create_app(settings),
        host=settings.http_host,
        port=settings.http_port,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
