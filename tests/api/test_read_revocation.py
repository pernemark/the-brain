"""Revocation between requests and inside one run, and identity and entitlement in one snapshot
(M10-1 criteria 10 and 11). Real PostgreSQL, a pool of one connection; changes are committed on
another connection. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from brain.api.run_identity import ConnectionFactory
from brain.api.snapshot import Connection
from brain.core import service_identities as si
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.corpus_reads import NEVER, corpus_reads, grant, paths, total
from tests.api.read_support import ASSETS, TWICE, pool_settings, query_text, reads_app
from tests.api.run_support import (
    FORBIDDEN_BODY,
    TEAM_A,
    AConn,
    new_service,
    new_source,
    raw,
    set_enabled,
)
from tests.permissions.leak.corpus import Corpus

pytestmark = pytest.mark.anyio


# --- criterion 10: between requests (D13) -------------------------------------------------------


async def test_a_revocation_committed_between_requests_is_seen(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    x, main = corpus.ids["a1"], corpus.source
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        seen = await run.asset("alice", x)
        before = await run.listed("alice", main)
        await grant(corpus_conn, corpus, x, "editors")
        hidden = await run.asset("alice", x)
        missing = await run.asset("alice", NEVER)
        after = await run.listed("alice", main)
    assert seen.status_code == 200
    assert raw(hidden) == raw(missing)
    assert hidden.status_code == 404
    gone = [p for p in paths(before) if p not in paths(after)]
    assert len(gone) == 1
    assert "a1-" in gone[0]
    assert total(after) == total(before) - 1
    assert before.json()["pid"] == after.json()["pid"]


async def test_a_source_disabled_between_requests_is_seen(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    x = corpus.ids["a3"]
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        seen = await run.asset("alice", x)
        before = await run.listed("alice", corpus.source)
        await set_enabled(corpus_conn, corpus.source, False)
        hidden = await run.asset("alice", x)
        missing = await run.asset("alice", NEVER)
        after = await run.listed("alice", corpus.source)
        never = await run.listed("alice", NEVER)
    assert seen.status_code == 200
    assert paths(before)
    assert raw(hidden) == raw(missing)
    assert raw(after) == raw(never)


async def test_a_service_identity_disabled_between_requests_is_403(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        first = await run.listed("indexer", corpus.source)
        await si.upsert(corpus_conn, run.service, enabled=False)
        second = await run.listed("indexer", corpus.source)
    assert first.status_code == 200
    assert paths(first)
    assert second.status_code == 403
    assert second.content == FORBIDDEN_BODY


# --- criterion 10: inside one run (one snapshot) ------------------------------------------------


async def test_a_revocation_during_a_run_is_not_seen_by_it_but_by_the_next(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    x, main = corpus.ids["a1"], corpus.source
    parked, release = asyncio.Event(), asyncio.Event()

    async def gate() -> None:
        parked.set()
        await release.wait()

    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        run.reads.gate = gate
        running = asyncio.create_task(
            run.reads.get(TWICE.format(x), run.token("alice"), params={"source": str(main)})
        )
        await asyncio.wait_for(parked.wait(), 5)
        await grant(corpus_conn, corpus, x, "editors")  # committed while the run is parked
        release.set()
        during = await asyncio.wait_for(running, 5)
        run.reads.gate = _open
        next_one = await run.asset("alice", x)
        listed = await run.listed("alice", main)
    body = during.json()
    assert during.status_code == 200
    assert body["first"] == body["second"]
    assert body["first"]["asset"]["id"] == str(x)
    assert next_one.status_code == 404
    assert total(listed) == sum(row["total"] for row in body["first"]["counts"]) - 1


async def _open() -> None:
    return None


# --- criterion 11: identity and entitlement in one snapshot (M03-3 note S3) --------------------


class AfterStatement:
    """A delegating proxy around the pooled connection (a stand-in for the test only): right
    after the first statement whose text holds ``marker``, it awaits ``change`` once."""

    def __init__(self, inner: Connection, marker: bytes, hook: Hook) -> None:
        self._inner = inner
        self._marker = marker
        self._hook = hook

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        cursor = await self._inner.execute(query, params)
        if self._marker in query_text(query) and not self._hook.fired:
            self._hook.fired = True
            await self._hook.change()
        return cursor


class Hook:
    def __init__(self, change: Callable[[], Awaitable[None]]) -> None:
        self.change = change
        self.fired = False


def after(inner: ConnectionFactory, marker: bytes, hook: Hook) -> ConnectionFactory:
    @asynccontextmanager
    async def connect() -> AsyncIterator[Connection]:
        async with inner() as conn:
            yield cast(Connection, AfterStatement(conn, marker, hook))

    return connect


MAPPING = FakeMappingProvider(members={"alice": ["team-a"]}, groups={"team-a": [TEAM_A]})


@pytest.mark.parametrize("change", ["disable its only source", "add a source to its set"])
async def test_a_service_scope_is_the_snapshot_state(
    db_url: str, aconn: AConn, tmp_path: Path, change: str
) -> None:
    only, extra = await new_source(aconn), await new_source(aconn)
    await new_service(aconn, "indexer", [only])
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=MAPPING)

    async def commit_change() -> None:
        if change == "disable its only source":
            await set_enabled(aconn, only, False)
        else:
            await si.set_sources(aconn, "indexer", [only, extra])

    hook = Hook(commit_change)
    reads.configure(connections=after(reads.config.connections, b"FROM service_identit", hook))
    token = reads.token("service", "indexer")
    async with reads.app.router.lifespan_context(reads.app):
        during = await reads.get(ASSETS, token, params={"source": str(only)})
        following = await reads.get(ASSETS, token, params={"source": str(only)})
    assert hook.fired
    assert during.status_code == following.status_code == 200
    assert reads.seen[0].scope.sources == frozenset({only})
    expected: frozenset[UUID] = (
        frozenset() if change == "disable its only source" else frozenset({only, extra})
    )
    assert reads.seen[1].scope.sources == expected


async def test_a_user_scope_is_the_snapshot_state(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    kept, dropped = await new_source(aconn), await new_source(aconn)
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=MAPPING)

    async def disable() -> None:
        await set_enabled(aconn, dropped, False)

    hook = Hook(disable)
    # Right after the settings read that takes the snapshot, before the entitlement is read.
    marker = b"current_setting('transaction_isolation')"
    reads.configure(connections=after(reads.config.connections, marker, hook))
    token = reads.token("user", "alice")
    async with reads.app.router.lifespan_context(reads.app):
        await reads.get(ASSETS, token, params={"source": str(kept)})
        await reads.get(ASSETS, token, params={"source": str(kept)})
    assert hook.fired
    assert reads.seen[0].scope.sources == frozenset({kept, dropped})
    assert reads.seen[1].scope.sources == frozenset({kept})
