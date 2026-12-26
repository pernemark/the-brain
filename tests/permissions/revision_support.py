"""Fixtures of the revision facts tests (M10-11): assets with revisions, and every invisible case.
Real PostgreSQL rows, synthetic data only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from brain.core.catalog import revisions
from brain.core.catalog.revisions import RevisionInput
from brain.permissions import collection_states
from brain.permissions.revision_facts import RevisionFacts, Unavailable, current, pinned
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions.support import (
    DAY,
    FRESHNESS,
    AConn,
    change,
    grant,
    new_asset,
    new_source,
    scope,
    set_enabled,
    user,
)

TEAM = "fake:team/readers"
ALICE = user("alice", TEAM)
CAPTURED = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)
HASH = "ab" * 32
LONG_AGO = timedelta(days=400)  # the evidence of an older revision may be older than any window


async def one(conn: AConn, query: str, *params: Any) -> tuple[Any, ...]:
    row = await (await conn.execute(query.encode(), params)).fetchone()
    assert row is not None
    return tuple(row)


async def add_revision(
    conn: AConn,
    asset_id: UUID,
    name: str,
    *,
    status: str = "fetched",
    link: str | None = None,
    at: datetime = CAPTURED,
    make_current: bool = True,
) -> UUID:
    fetched = status == "fetched"
    revision_id = await revisions.record(
        conn,
        asset_id,
        RevisionInput(
            source_revision=name,
            crawl_status=status,
            content_hash=HASH if fetched else None,
            canonical_url=link,
            fetched_at=at,
            reason=None if fetched else status,
        ),
    )
    if make_current:
        await conn.execute(
            "UPDATE assets SET current_revision_id = %s WHERE id = %s", (revision_id, asset_id)
        )
    return revision_id


async def set_state(conn: AConn, asset_id: UUID, state: str, reason: str | None = None) -> None:
    await conn.execute(
        "INSERT INTO coverage_items (asset_id, source_id, state, reason, updated_at) "
        "SELECT id, source_id, %s, %s, now() FROM assets WHERE id = %s",
        (state, reason, asset_id),
    )


@dataclass
class World:
    """One source in scope and what the tests ask of it as ``ALICE``."""

    conn: AConn
    source: UUID
    sources: set[UUID] = field(default_factory=set)

    @property
    def scope(self) -> EffectiveScope:
        return scope(self.source, *self.sources, principals=ALICE)

    async def asset(
        self, *, source: UUID | None = None, kind: str = "added", then: str = TEAM
    ) -> UUID:
        """An asset with the fetched revisions ``r1-<id>`` (older) and ``r2-<id>`` (current).
        ``then`` could read ``r1`` when it was the current one, so nothing of that time hides it
        from ``ALICE``; that evidence is stale, so the asset is visible to nobody yet."""
        asset_id = await new_asset(self.conn, source or self.source, kind=kind)
        await add_revision(
            self.conn, asset_id, f"r1-{asset_id}", link=f"https://e.test/1/{asset_id}"
        )
        await grant(self.conn, asset_id, [then], read_at=datetime.now(UTC) - LONG_AGO)
        later = CAPTURED + timedelta(days=1)
        await add_revision(self.conn, asset_id, f"r2-{asset_id}", at=later)
        return asset_id

    async def visible(self) -> UUID:
        asset_id = await self.asset()
        await grant(self.conn, asset_id, [TEAM])
        return asset_id

    async def current(self, *asset_ids: Any, conn: Any = None) -> dict[UUID, RevisionFacts]:
        return await current(
            conn or self.conn, ALICE, self.scope, list(asset_ids), freshness=FRESHNESS
        )

    async def pinned(
        self, asset_id: Any, name: Any, conn: Any = None
    ) -> RevisionFacts | Unavailable | None:
        return await pinned(
            conn or self.conn, ALICE, self.scope, asset_id, name, freshness=FRESHNESS
        )


async def new_world(conn: AConn) -> World:
    return World(conn, await new_source(conn))


Case = Callable[[World], Awaitable[UUID]]


async def _deleted(world: World) -> UUID:
    asset_id = await world.visible()
    await change(world.conn, world.source, asset_id, "deleted")
    return asset_id


async def _tombstone(world: World) -> UUID:
    asset_id = await world.asset(kind="deleted")
    await grant(world.conn, asset_id, [TEAM])
    return asset_id


async def _retired(world: World) -> UUID:
    asset_id = await world.visible()
    row = await one(
        world.conn,
        "INSERT INTO collections (source_id, external_id, name) VALUES (%s, %s, 'c') RETURNING id",
        world.source,
        f"c-{uuid4()}",
    )
    await world.conn.execute(
        "UPDATE assets SET collection_id = %s WHERE id = %s", (row[0], asset_id)
    )
    assert asset_id in await world.current(asset_id)  # the collection is what hides it
    assert await collection_states.retire(world.conn, row[0]) is not None
    return asset_id


async def _disabled(world: World) -> UUID:
    other = await new_source(world.conn)
    world.sources.add(other)
    asset_id = await world.asset(source=other)
    await grant(world.conn, asset_id, [TEAM])
    assert asset_id in await world.current(asset_id)
    await set_enabled(world.conn, other, False)
    return asset_id


async def _out_of_scope(world: World) -> UUID:
    asset_id = await world.asset(source=await new_source(world.conn))
    await grant(world.conn, asset_id, ["public"])
    return asset_id


async def _no_evidence(world: World) -> UUID:
    asset_id = await world.asset()
    await world.conn.execute(
        "UPDATE assets SET current_evidence_id = NULL WHERE id = %s", (asset_id,)
    )
    return asset_id


async def _unknown(world: World) -> UUID:
    asset_id = await world.asset()
    await grant(world.conn, asset_id, [], status="unknown")
    return asset_id


async def _error(world: World) -> UUID:
    asset_id = await world.asset()
    await grant(world.conn, asset_id, [], status="error")
    return asset_id


async def _stale(world: World) -> UUID:
    asset_id = await world.asset()
    old = datetime.now(UTC) - timedelta(seconds=DAY + 1)
    await grant(world.conn, asset_id, [TEAM], read_at=old)
    return asset_id


async def _no_grant(world: World) -> UUID:
    asset_id = await world.asset()
    await grant(world.conn, asset_id, ["fake:team/others"])
    return asset_id


async def _never(world: World) -> UUID:
    return uuid4()


INVISIBLE: dict[str, Case] = {
    "deleted": _deleted,
    "tombstone": _tombstone,
    "retired collection": _retired,
    "disabled source": _disabled,
    "out of scope": _out_of_scope,
    "no evidence": _no_evidence,
    "unknown evidence": _unknown,
    "error evidence": _error,
    "stale evidence": _stale,
    "no grant": _no_grant,
    "never existed": _never,
}
