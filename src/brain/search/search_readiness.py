"""The readiness check of OpenSearch (``docs/work/M12-19.md``), joined to ``/readyz`` by the API.

One check asks for the alias of the document index, on a client of its own that it closes: that
proves the connection, the certificate, the password and the permission to read the alias. An alias
that does not exist yet is ready, but a bare ``404`` proves nothing, so then the node must also list
the alias's indexes, which OpenSearch answers with ``200`` and an empty object.

``/readyz`` needs no authentication, so callers share the check that is running: at any time at most
one login is on its way, however many ask. A finished check answers nobody else: there is no cache.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Final

from brain.config import Settings
from brain.core.health import CHECK_TIMEOUT_SECONDS, Check
from brain.search.opensearch_client import OpenSearchClient

REQUEST_TIMEOUT_SECONDS: Final = 3.0


async def _probe(settings: Settings) -> bool:
    # The bound of its own: no caller's time-out ends a shared check.
    async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
        client = OpenSearchClient(settings)
        try:
            if not await client.alias_targets(settings.search_index):
                await client.alias_indexes(settings.search_index)
        finally:
            await client.aclose()
    return True


def _retrieve(task: asyncio.Task[bool]) -> None:
    """Take the error of a check whose callers are all gone, or asyncio logs its traceback."""
    if not task.cancelled():
        task.exception()


class _SearchCheck:
    def __init__(self, settings: Settings) -> None:
        timeout = min(settings.search_timeout_seconds, REQUEST_TIMEOUT_SECONDS)
        self._settings = settings.model_copy(update={"search_timeout_seconds": timeout})
        self._running: asyncio.Task[bool] | None = None

    def __repr__(self) -> str:
        return "<SearchCheck>"

    async def __call__(self) -> bool:
        running = self._running
        if running is None or running.done():
            running = asyncio.create_task(_probe(self._settings))
            running.add_done_callback(_retrieve)
            self._running = running
        await asyncio.wait((running,))  # a caller that leaves does not cancel it for the others
        return running.result()


def _quiet_client_logs() -> None:
    """``httpx`` logs every request's URL at ``INFO``; keep the endpoint out of the logs."""
    logger = logging.getLogger("httpx")
    if logger.level < logging.WARNING:
        logger.setLevel(logging.WARNING)


def search_checks(settings: Settings) -> dict[str, Check]:
    """The check ``search`` if the deployment set ``search_url``, whatever its value."""
    if "search_url" not in settings.model_fields_set:
        return {}
    _quiet_client_logs()
    return {"search": _SearchCheck(settings)}
