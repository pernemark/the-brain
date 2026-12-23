"""The clients that ``search`` asks, one set per process (``docs/work/M10-3.md`` decisions 6, 7).

The app's lifespan opens them from the settings and closes them; building the app makes none, so it
reads no secret. When one cannot be built (a missing password file, a bad CA file), those already
open are closed, one line with the class name is logged, and ``search`` is unavailable until a
restart. Everything else of the app works.

The query embedder is this process's own: one attempt, and a time-out of at most a quarter of the
run's hold bound, so that a hanging embeddings service costs a part of the run and the search goes
on with keywords. This is the only module of ``brain.api`` that names the adapter (ADR 0003).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from brain.config import Settings
from brain.core.embeddings import Embedder
from brain.core.http_embedder import HttpEmbedder
from brain.core.library_logs import quiet_library_logs
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient

_log = logging.getLogger("brain.api.search_engines")


@dataclass(frozen=True, repr=False)
class SearchEngines:
    """The document index and its alias, the query embedder if one is configured, and the code
    index."""

    documents: OpenSearchClient
    alias: str
    embedder: Embedder | None
    code: ZoektClient

    def __repr__(self) -> str:
        return "<SearchEngines>"


def _embedder_settings(settings: Settings) -> Settings:
    seconds = min(settings.embeddings_timeout_seconds, settings.api_run_timeout_seconds / 4)
    return settings.model_copy(
        update={"embeddings_max_attempts": 1, "embeddings_timeout_seconds": seconds}
    )


def _quiet_client_logs() -> None:
    """``httpx`` logs every request's URL at ``INFO``, and ``httpcore`` its headers at
    ``DEBUG``: keep both out of the logs."""
    quiet_library_logs()
    logger = logging.getLogger("httpx")
    if logger.level < logging.WARNING:
        logger.setLevel(logging.WARNING)


async def _open(settings: Settings, stack: AsyncExitStack) -> SearchEngines:
    """Build the clients, each closed by ``stack`` in reverse order."""
    _quiet_client_logs()
    documents = OpenSearchClient(settings)
    stack.push_async_callback(documents.aclose)
    code = ZoektClient(settings)
    stack.push_async_callback(code.aclose)
    embedder: HttpEmbedder | None = None
    if settings.embeddings_endpoint is not None:
        embedder = HttpEmbedder(_embedder_settings(settings))
        stack.push_async_callback(embedder.aclose)
    return SearchEngines(documents, settings.search_index, embedder, code)


class EngineSlot:
    """The engines of one app. ``given`` engines are used as they are and never closed here;
    without them, :meth:`lifespan` opens them, and there are none before and after it."""

    def __init__(self, settings: Settings, given: SearchEngines | None) -> None:
        self._settings = settings
        self._given = given
        self._opened: SearchEngines | None = None

    def __repr__(self) -> str:
        return "<EngineSlot>"

    def current(self) -> SearchEngines | None:
        return self._opened if self._given is None else self._given

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        if self._given is not None:
            yield
            return
        async with AsyncExitStack() as stack:
            try:
                self._opened = await _open(self._settings, stack)
            except Exception as exc:
                # The class name only: the text can hold a path of the deployment.
                _log.error(
                    "search engines unavailable", extra={"fields": {"error": type(exc).__name__}}
                )
                await stack.aclose()
            try:
                yield
            finally:
                self._opened = None
