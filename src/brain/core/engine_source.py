"""Building what a handler hands the connector: the ``Source`` and the checked connector.

The engine obtains every connector through ``connector_api.get(type)()`` (a ``CheckedConnector``)
and never calls a factory or a connector directly. A ``Source`` carries the core's file secret
reader for the source's effective secret names (``docs/work/M12-7.md``: those referenced under its
``*_ref`` keys, and bound by the operator to the current configuration, less the platform's own and
another source's entered credentials (``docs/work/M13-2.md``);
the source row and its binding are read in one ``REPEATABLE READ`` transaction at job start, and
references that are not effective are logged once, by count), the configured item limit, never
the default one (``docs/work/M02-5.md``, amendments M02-8 2 and 13), and the source's
:class:`~brain.core.fetch_client.Fetcher` (``docs/work/M04-1.md`` 2): built for the row's id by
:data:`fetcher_factory`, with the real resolver and transport. The real fetcher holds no pooled
connection (one connection per hop), so nothing of it outlives the job. Tests replace
:data:`fetcher_factory` (one injection point) with ``brain.testing.fake_fetch.replay_fetcher``.
The source's Git mirror store comes from :data:`mirrors_factory`, built with that same fetcher
(``docs/work/M05-7.md``; the unavailable store when ``git_mirror_dir`` is unset). Every source,
whatever its connector type, carries the operator's local roots (``BRAIN_LOCAL_ROOTS``,
``docs/work/M04-16.md``), built for the row's id; unset, they allow nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from brain import config
from brain.core import connector_api
from brain.core.catalog import sources
from brain.core.catalog.secret_bindings import get as get_binding
from brain.core.connector_source import referenced_secrets
from brain.core.engine_env import Env
from brain.core.engine_errors import SourceUnavailable
from brain.core.fetch_client import Fetcher
from brain.core.fetch_resolver import SystemResolver
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.core.git_mirror import MirrorStore, real_mirrors
from brain.core.local_roots import allowed_local_roots
from brain.core.secret_binding_policy import (
    Binding,
    binding_state,
    config_digest,
    effective_names,
)
from brain.core.secret_refs import file_secret_reader

logger = logging.getLogger(__name__)


_SNAPSHOT = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


@dataclass(frozen=True, repr=False)
class Loaded:
    """A source row and its secret binding, read in one snapshot."""

    row: sources.Source
    binding: Binding | None

    def __repr__(self) -> str:
        return f"<Loaded {self.row.id}>"


async def load_source(env: Env, source_id: UUID) -> Loaded | None:
    """The source row and its binding (one ``REPEATABLE READ`` transaction, so the binding is the
    one stored with this configuration), ``SourceUnavailable`` when the catalog has none, None
    when it is disabled (the job ends without work and without a run row). A failing read of the
    binding fails the job: there is no fallback to the configuration's references."""
    async with env.connect() as conn, conn.transaction():
        await conn.execute(_SNAPSHOT)
        row = await sources.get(conn, source_id)
        binding = None if row is None else await get_binding(conn, source_id)
    if row is None:
        raise SourceUnavailable()
    if not row.enabled:
        logger.info("source disabled", extra={"fields": {"source_id": str(source_id)}})
        return None
    return Loaded(row, binding)


def real_fetcher(settings: config.Settings, source_id: UUID) -> Fetcher:
    """The fetcher of one source: its policy, the system resolver and the HTTP transport."""
    return Fetcher(
        for_source(settings, source_id),
        SystemResolver(settings.fetch_dns_timeout_seconds),
        HttpTransport(settings.fetch_ca_file),
    )


fetcher_factory: Callable[[config.Settings, UUID], Fetcher] = real_fetcher
# The source's Git mirror store (``docs/work/M05-7.md``), built with the source's own fetcher.
mirrors_factory: Callable[[config.Settings, UUID, Fetcher], MirrorStore] = real_mirrors


def bound_names(loaded: Loaded, settings: config.Settings) -> frozenset[str]:
    """The source's effective secret names; logs once, by count, the references that are not."""
    row = loaded.row
    referenced = referenced_secrets(row.config)
    digest = config_digest(row.connector_type, row.config)
    effective = effective_names(
        referenced,
        loaded.binding,
        digest,
        settings.embeddings_credential_ref,
    )
    state = binding_state(referenced, loaded.binding, digest, effective)
    if state is not None:
        fields = {
            "source_id": str(row.id),
            "unbound": len(referenced - effective),
            "binding": state,
        }
        logger.warning("source secrets not bound", extra={"fields": fields})
    return effective


def source_for(loaded: Loaded, settings: config.Settings) -> connector_api.Source:
    row = loaded.row
    fetcher = fetcher_factory(settings, row.id)
    return connector_api.Source(
        row.id,
        row.connector_type,
        row.config,
        file_secret_reader(settings, source_id=row.id, bound=bound_names(loaded, settings)),
        connector_api.SourceLimits(max_item_bytes=settings.max_item_bytes),
        fetcher,
        mirrors_factory(settings, row.id, fetcher),
        local_roots=allowed_local_roots(settings.local_roots, row.id),
    )


def connector_for(row: sources.Source) -> connector_api.CheckedConnector:
    connector = connector_api.get(row.connector_type)()
    assert isinstance(connector, connector_api.CheckedConnector)
    return connector
