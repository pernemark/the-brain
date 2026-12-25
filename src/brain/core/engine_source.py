"""Building what a handler hands the connector: the ``Source`` and the checked connector.

The engine obtains every connector through ``connector_api.get(type)()`` (a ``CheckedConnector``)
and never calls a factory or a connector directly. A ``Source`` carries the core's file secret
reader for the source's effective secret names (``docs/work/M12-7.md``: those referenced under its
``*_ref`` keys, and bound by the operator to the current configuration, less the platform's own and
another source's entered credentials (``docs/work/M13-2.md``);
the source row and its binding are read in one ``REPEATABLE READ`` transaction at job start, and
references that are not effective are logged once, by count; the values are read ahead and fixed for
the job, :func:`settled_source`), the configured item limit, never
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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from brain import config
from brain.core import connector_api
from brain.core.catalog import sources
from brain.core.catalog.secret_bindings import get as get_binding
from brain.core.connector_source import referenced_secrets
from brain.core.engine_env import Env
from brain.core.engine_errors import SourceChanging, SourceUnavailable
from brain.core.fetch_client import Fetcher
from brain.core.fetch_resolver import SystemResolver
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.core.git_mirror import MirrorStore, real_mirrors
from brain.core.local_roots import allowed_local_roots
from brain.core.secret_ahead import SecretThreads, read_ahead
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


def _names(loaded: Loaded, settings: config.Settings) -> tuple[frozenset[str], str, frozenset[str]]:
    """The names the source references, the digest of its settings, and its effective names."""
    row = loaded.row
    referenced = referenced_secrets(row.config)
    digest = config_digest(row.connector_type, row.config)
    named = settings.embeddings_credential_ref
    return referenced, digest, effective_names(referenced, loaded.binding, digest, named)


def bound_names(loaded: Loaded, settings: config.Settings) -> frozenset[str]:
    """The source's effective secret names; logs once, by count, the references that are not."""
    referenced, digest, effective = _names(loaded, settings)
    state = binding_state(referenced, loaded.binding, digest, effective)
    if state is not None:
        fields = {
            "source_id": str(loaded.row.id),
            "unbound": len(referenced - effective),
            "binding": state,
        }
        logger.warning("source secrets not bound", extra={"fields": fields})
    return effective


async def source_for(
    loaded: Loaded, settings: config.Settings, threads: SecretThreads | None = None
) -> connector_api.Source:
    """The ``Source`` of ``loaded``, its credentials read ahead (``secret_ahead.read_ahead``); hold
    no database connection meanwhile. A job goes through :func:`settled_source`. Whatever builds
    more than one passes its ``threads``: a new pair is for a single use."""
    row = loaded.row
    reader = file_secret_reader(settings, source_id=row.id, bound=bound_names(loaded, settings))
    secrets = await read_ahead(reader, row.id, threads or SecretThreads())
    fetcher = fetcher_factory(settings, row.id)
    return connector_api.Source(
        row.id,
        row.connector_type,
        row.config,
        secrets,
        connector_api.SourceLimits(max_item_bytes=settings.max_item_bytes),
        fetcher,
        mirrors_factory(settings, row.id, fetcher),
        local_roots=allowed_local_roots(settings.local_roots, row.id),
    )


async def settled_source(
    load: Callable[[], Awaitable[Loaded | None]], settings: config.Settings, threads: SecretThreads
) -> tuple[Loaded, connector_api.Source] | None:
    """What ``load`` gives and its ``Source``, with credentials that belong to these very settings
    (``docs/work/M12-66.md`` decision 5); None when ``load`` gives None.

    A credential typed for a new address must never go to the old one. It is stored after the edit,
    so the settings are loaded again after the files were read: if they are the same (``updated_at``
    included, so a change that was taken back counts), no such credential can be among the values.
    If they differ, all of it is done again from the new ones, once, and then it is
    :class:`SourceChanging`. A source without an effective name reads no file and is loaded once."""
    loaded = await load()
    for _ in range(2):
        if loaded is None:
            return None
        source = await source_for(loaded, settings, threads)
        if not _names(loaded, settings)[2]:
            return loaded, source
        read_for, loaded = loaded, await load()
        if loaded == read_for:
            return read_for, source
    if loaded is None:
        return None
    raise SourceChanging()


async def for_job(env: Env, source_id: UUID) -> tuple[Loaded, connector_api.Source] | None:
    """What a job works with, fixed from here to its end. Called before the job opens its run."""
    return await settled_source(
        lambda: load_source(env, source_id), env.settings, env.secret_threads
    )


def connector_for(row: sources.Source) -> connector_api.CheckedConnector:
    connector = connector_api.get(row.connector_type)()
    assert isinstance(connector, connector_api.CheckedConnector)
    return connector
