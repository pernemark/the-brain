"""A rig for the M12-7 engine tests: a connector that reads its secret in ``changes`` and records
the outcome, the source's configuration set through ``sources.upsert``, and bindings made through
the operator path (``catalog.secret_bindings.bind``). Synthetic names and values only."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import secret_bindings, sources
from brain.core.connector_api import ChangeBatch, Checkpoint, SecretUnavailable, Source
from brain.core.secret_binding_policy import config_digest
from tests.core.engine_support import HookedConnector, Rig, make_rig

REFUSED = "refused"


class SecretProbe(HookedConnector):
    """Reads ``credential_ref`` in ``changes`` (a sync) and ``discover`` (a reconcile) and
    records ``read:<value>`` or ``refused``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.outcomes: list[str] = []
        self.errors: list[SecretUnavailable] = []
        self.sources: list[Source] = []
        self.raise_refusal = False  # as a real connector would: the run fails

    def _probe(self, source: Source) -> None:
        self.sources.append(source)
        try:
            self.outcomes.append("read:" + source.secret("credential_ref").reveal())
        except SecretUnavailable as error:
            self.errors.append(error)
            self.outcomes.append(REFUSED)
            if self.raise_refusal:
                raise

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._probe(source)
        return await super().changes(source, checkpoint)

    async def discover(self, source: Source) -> Any:
        self._probe(source)
        return await super().discover(source)


@asynccontextmanager
async def probe_rig(url: str, secrets_dir: Path, **settings: Any) -> AsyncIterator[Rig]:
    async with make_rig(url, connector_cls=SecretProbe, secrets_dir=secrets_dir, **settings) as rig:
        yield rig


def probe(rig: Rig) -> SecretProbe:
    assert isinstance(rig.connector, SecretProbe)
    return rig.connector


async def configure(rig: Rig, config: dict[str, Any], source_id: UUID | None = None) -> str:
    """Set the source's configuration (by name, as an operator or author would) and return the
    digest of the row as stored."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        row = await sources.get(conn, source_id or rig.source_id)
        assert row is not None
        stored = await sources.upsert(
            conn,
            name=row.name,
            connector_type=row.connector_type,
            config=config,
            schedule=row.schedule,
            reconcile_schedule=row.reconcile_schedule,
        )
    return config_digest(stored.connector_type, stored.config)


async def bind_names(rig: Rig, *names: str, source_id: UUID | None = None) -> None:
    """Bind ``names`` to the source's current configuration through the operator path."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        row = await sources.get(conn, source_id or rig.source_id)
        assert row is not None
        await secret_bindings.bind(
            conn,
            row.id,
            list(names),
            expected_config_digest=config_digest(row.connector_type, row.config),
            settings_named=None,
        )


async def unbind(rig: Rig, source_id: UUID | None = None) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        assert await secret_bindings.unbind(conn, source_id or rig.source_id)


async def force_binding(rig: Rig, digest: str, *names: str) -> None:
    """A row written directly, bypassing ``bind`` (a platform name, say)."""
    await rig.rows(
        "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
        "VALUES (%s, %s, %s) ON CONFLICT (source_id) DO UPDATE SET "
        "config_digest = EXCLUDED.config_digest, secret_names = EXCLUDED.secret_names",
        rig.source_id,
        digest,
        list(names),
    )
