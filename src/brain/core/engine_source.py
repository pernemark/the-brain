"""Building what a handler hands the connector: the ``Source`` and the checked connector.

The engine obtains every connector through ``connector_api.get(type)()`` (a ``CheckedConnector``)
and never calls a factory or a connector directly. A ``Source`` carries the core's file secret
reader (scoped by ``Source`` to the secret names under its own ``*_ref`` keys) and the configured
item limit, never the default one (``docs/work/M02-5.md``, amendments M02-8 2 and 13), and the
source's :class:`~brain.core.fetch_client.Fetcher` (``docs/work/M04-1.md`` 2): built for the
row's id by :data:`fetcher_factory`, with the real resolver and transport. The real fetcher holds
no pooled connection (one connection per hop), so nothing of it outlives the job. Tests replace
:data:`fetcher_factory` (one injection point) with ``brain.testing.fake_fetch.replay_fetcher``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID

from brain import config
from brain.core import connector_api
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.engine_errors import SourceUnavailable
from brain.core.fetch_client import Fetcher
from brain.core.fetch_resolver import SystemResolver
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.core.secret_refs import file_secret_reader

logger = logging.getLogger(__name__)


async def load_source(env: Env, source_id: UUID) -> sources.Source | None:
    """The source row, ``SourceUnavailable`` when the catalog has none, None when it is disabled
    (the job ends without work and without a run row)."""
    async with env.connect() as conn:
        row = await sources.get(conn, source_id)
    if row is None:
        raise SourceUnavailable()
    if not row.enabled:
        logger.info("source disabled", extra={"fields": {"source_id": str(source_id)}})
        return None
    return row


def real_fetcher(settings: config.Settings, source_id: UUID) -> Fetcher:
    """The fetcher of one source: its policy, the system resolver and the HTTP transport."""
    return Fetcher(
        for_source(settings, source_id),
        SystemResolver(settings.fetch_dns_timeout_seconds),
        HttpTransport(settings.fetch_ca_file),
    )


fetcher_factory: Callable[[config.Settings, UUID], Fetcher] = real_fetcher


def source_for(row: sources.Source, settings: config.Settings) -> connector_api.Source:
    return connector_api.Source(
        row.id,
        row.connector_type,
        row.config,
        file_secret_reader(settings),
        connector_api.SourceLimits(max_item_bytes=settings.max_item_bytes),
        fetcher_factory(settings, row.id),
    )


def connector_for(row: sources.Source) -> connector_api.CheckedConnector:
    connector = connector_api.get(row.connector_type)()
    assert isinstance(connector, connector_api.CheckedConnector)
    return connector
