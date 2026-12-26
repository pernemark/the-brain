"""M12-12 criteria 2 and 6: ``brain.permissions.collection_states``, the decision in the retiring
transaction, and a missing collection row. Real PostgreSQL; synthetic data only (the retired
corpus of ``leak/retired_corpus.py``, made-up source names and collection ids).

Catalog rows come from the fake connector and the real sync and reconcile. The only direct SQL
writes are in :func:`test_missing_collection_row_reads_retired`, on a throwaway database.
"""

from __future__ import annotations

import logging
import unicodedata
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.core.catalog import evidence
from brain.core.migrate import upgrade
from brain.core.principals import Subject, parse_principal
from brain.permissions import collection_states, evaluator
from brain.permissions.collection_states import INVALID, CollectionState
from brain.permissions.scope_policy import EffectiveScope
from brain.testing import services
from brain.testing.postgres import MIGRATIONS, temporary_database
from tests.core.engine_support import Rig, make_rig
from tests.permissions.leak.harness import CountingConnection
from tests.permissions.leak.retired_corpus import (
    FRESHNESS,
    ITEMS,
    LIVE,
    RETIRED,
    SUBJECTS,
    AConn,
    Corpus,
    Item,
    add_item,
    fresh_corpus,
    named_rig,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def retired() -> AsyncIterator[Corpus]:
    async with fresh_corpus() as made:
        yield made


@pytest.fixture
def own_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


def _connect(url: str, autocommit: bool = True) -> Any:
    return psycopg.AsyncConnection.connect(url, autocommit=autocommit)


async def _collections(rig: Rig, *names: str) -> None:
    """Declare ``names`` at the source and let a reconcile record them."""
    for name in names:
        rig.backend.collection(name, f"Collection {name}")
    await rig.reconcile()


async def _all_rows(url: str) -> list[tuple[Any, ...]]:
    async with await _connect(url) as conn:
        cursor = await conn.execute(
            b"SELECT id, source_id, external_id, name, retired_at FROM collections"
        )
        return sorted((tuple(row) for row in await cursor.fetchall()), key=repr)


# Mixed case, so ``lower`` on either side of the comparison changes the answer.
NFC = unicodedata.normalize("NFC", "K\u00e9-Src")
EXT = unicodedata.normalize("NFC", "K\u00e9-1")


@pytest.mark.parametrize("first", ["named", "other"])
async def test_find_is_exact(own_url: str, first: str) -> None:
    async with (
        make_rig(own_url) as base_one,
        make_rig(own_url) as base_two,
    ):
        order = [(base_one, NFC), (base_two, "find-other")]
        if first == "other":
            order.reverse()
        made = {}
        for base, name in order:  # sources and collections created in this order
            made[name] = await named_rig(base, name)
            await _collections(made[name], "c1", EXT)
        named, other = made[NFC], made["find-other"]
        async with await _connect(own_url) as conn:
            found = await collection_states.find(conn, NFC, EXT)
            assert found is not None
            assert (found.source_id, found.source_name, found.external_id) == (
                named.source_id,
                NFC,
                EXT,
            )
            assert found.retired_at is None
            c1 = await collection_states.find(conn, NFC, "c1")
            other_c1 = await collection_states.find(conn, "find-other", "c1")
            assert c1 is not None
            assert other_c1 is not None
            assert c1.source_id == named.source_id
            assert other_c1.source_id == other.source_id
            assert c1.id != other_c1.id
            for source, external in (
                (NFC.upper(), EXT),
                (NFC.lower(), EXT),
                (NFC.swapcase(), EXT),
                (f" {NFC}", EXT),
                (f"{NFC} ", EXT),
                (unicodedata.normalize("NFD", NFC), EXT),
                (NFC, EXT.upper()),
                (NFC, EXT.lower()),
                (NFC, f" {EXT}"),
                (NFC, f"{EXT} "),
                (NFC, unicodedata.normalize("NFD", EXT)),
                ("no-such-source", "c1"),
                (NFC, "c2"),
            ):
                assert await collection_states.find(conn, source, external) is None, (
                    source,
                    external,
                )


async def test_list_pages_in_c_order(own_url: str) -> None:
    prefixes = ("a", "B", "c", "D", "\u00e9", "_", "Z", "e")
    names = [f"{prefixes[i % len(prefixes)]}{i:03d}" for i in range(205)]
    async with make_rig(own_url) as base:
        rig = await named_rig(base, "list-src")
        await _collections(rig, *names)
        async with await _connect(own_url) as conn:
            cursor = await conn.execute(
                b"SELECT external_id FROM collections WHERE source_id = %s ORDER BY external_id",
                (rig.source_id,),
            )
            default_order = [row[0] for row in await cursor.fetchall()]
            assert default_order != sorted(names), "the default collation must differ from C"
            retired = {}
            for name in names[::17]:
                state = await collection_states.find(conn, "list-src", name)
                assert state is not None
                retired[name] = await collection_states.retire(conn, state.id)
            listed: list[CollectionState] = []
            after = None
            for _ in range(4):  # 205 rows: three pages and an empty one
                page = await collection_states.list_for_source(
                    conn, "list-src", after=after, limit=100
                )
                assert len(page) <= 100
                if not page:
                    break
                listed.extend(page)
                after = page[-1].external_id
            assert not page, "paging must end"
            assert [s.external_id for s in listed] == sorted(names)
            for state in listed:
                assert state.source_name == "list-src"
                assert state.source_id == rig.source_id
                assert state.retired_at == retired.get(state.external_id)
            assert await collection_states.list_for_source(conn, "no-such-source") == []


async def test_input_checks(own_url: str) -> None:
    async with await _connect(own_url) as inner:
        conn: Any = CountingConnection(inner)
        states: Any = collection_states  # the wrong types are the point
        calls: list[Any] = [
            states.list_for_source(conn, "s", limit=bad) for bad in (0, 1001, True, 1.0, "5")
        ]
        calls += [
            states.find(conn, 1, "c1"),
            states.find(conn, "s", b"c1"),
            states.find(conn, None, "c1"),
            states.list_for_source(conn, b"s"),
            states.list_for_source(conn, "s", after=1),
            states.list_for_source(conn, "s", after=b"x"),
            states.retire(conn, str(uuid.uuid4())),
            states.reinstate(conn, str(uuid.uuid4())),
            states.retire(conn, uuid.uuid4().int),
        ]
        for call in calls:
            with pytest.raises(ValueError, match=f"^{INVALID}$") as info:
                await call
            assert str(info.value) == INVALID
        assert conn.statements == 0


async def test_retire_is_idempotent(retired: Corpus) -> None:
    collection = retired.collections["A"]
    before = await _all_rows(retired.url)
    async with await _connect(retired.url, autocommit=False) as conn:
        now = (await (await conn.execute(b"SELECT now()")).fetchone() or [None])[0]
        first = await collection_states.retire(conn, collection)
        await conn.commit()
    assert first is not None
    assert first > now  # the clock behind the lock, not the start of the transaction (M12-96)
    assert first.tzinfo is not None
    assert first.utcoffset() == timedelta(0)
    async with await _connect(retired.url, autocommit=False) as conn:
        await conn.execute(b"SELECT pg_sleep(0.01)")
        assert await collection_states.retire(conn, collection) == first
        await conn.commit()
    async with await _connect(retired.url) as conn:
        state = await collection_states.find(conn, "retire-src", "A")
        assert state is not None
        assert state.retired_at == first
        assert await collection_states.reinstate(conn, collection) is True
        assert await collection_states.reinstate(conn, collection) is False
        unknown = uuid.uuid4()
        live = await _all_rows(retired.url)
        assert await collection_states.retire(conn, unknown) is None
        assert await collection_states.reinstate(conn, unknown) is None
        assert await _all_rows(retired.url) == live == before


async def _found(url: str, source_name: str, external_id: str) -> CollectionState:
    async with await _connect(url) as conn:
        state = await collection_states.find(conn, source_name, external_id)
    assert state is not None
    assert (state.source_name, state.external_id) == (source_name, external_id)
    return state


async def test_writes_touch_one_row(retired: Corpus) -> None:
    b = await _found(retired.url, "retire-src", "B")
    assert b.id == retired.collections["B"]
    async with await _connect(retired.url) as conn:
        assert await collection_states.retire(conn, b.id) is not None
    rows = {row[0]: row for row in await _all_rows(retired.url)}
    b_retired = rows[b.id][4]
    assert b_retired is not None
    assert [key for key, row in rows.items() if row[4] is not None] == [b.id]
    target = await _found(retired.url, "other-src", "A")
    assert target.id == retired.collections["other:A"]
    async with await _connect(retired.url) as conn:
        assert await collection_states.retire(conn, target.id) is not None
    after = {row[0]: row for row in await _all_rows(retired.url)}
    assert after[target.id][4] is not None
    assert {k: v for k, v in after.items() if k != target.id} == {
        k: v for k, v in rows.items() if k != target.id
    }
    async with await _connect(retired.url) as conn:
        assert await collection_states.reinstate(conn, target.id) is True
    again = {row[0]: row for row in await _all_rows(retired.url)}
    assert again == rows
    assert again[b.id][4] == b_retired


async def test_savepoint_only(retired: Corpus) -> None:
    collection = retired.collections["A"]
    async with await _connect(retired.url, autocommit=False) as conn:
        await conn.execute(b"SELECT 1")
        status = conn.info.transaction_status
        assert status == TransactionStatus.INTRANS
        assert await collection_states.retire(conn, collection) is not None
        assert conn.info.transaction_status == status
        assert await collection_states.find(conn, "retire-src", "A") is not None
        assert conn.info.transaction_status == status
        assert await collection_states.list_for_source(conn, "retire-src")
        assert conn.info.transaction_status == status
        await conn.rollback()
    async with await _connect(retired.url) as conn:
        state = await collection_states.find(conn, "retire-src", "A")
        assert state is not None
        assert state.retired_at is None
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert await collection_states.reinstate(conn, collection) is False
        assert conn.info.transaction_status == TransactionStatus.IDLE
    async with await _connect(retired.url, autocommit=False) as conn:
        await conn.execute(b"SELECT 1")
        assert await collection_states.reinstate(conn, collection) is False
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        await conn.rollback()


async def _visible(conn: AConn, corpus: Corpus, subject: Subject, ids: list[UUID]) -> set[UUID]:
    scope = EffectiveScope(frozenset(corpus.sources), subject.principals, narrowed=False)
    return await evaluator.visible(conn, subject, scope, ids, freshness=FRESHNESS)


async def test_sync_after_retire_keeps_state(retired: Corpus) -> None:
    stored = await retired.retire()
    fresh = Item("an", 9, "retire", "A", ("readers", "admins", "public"))
    add_item(retired.rig, fresh)
    await retired.rig.sync()
    await retired.rig.reconcile()
    await retired.assert_retired_not_deleted()
    # Either the sync held the new item back (absent) or it wrote it (present); a present row
    # must be invisible. Two rows cannot exist (unique key), so more than one is a failure.
    found = await retired.rig.rows(
        "SELECT id FROM assets WHERE source_id = %s AND external_id = %s",
        retired.rig.source_id,
        fresh.ext,
    )
    assert len(found) <= 1, found
    branch = "present" if found else "absent"
    logging.getLogger(__name__).info("new item after retire: %s", branch)
    new_ids = [row[0] for row in found]
    async with await _connect(retired.url) as conn:
        state = await collection_states.find(conn, "retire-src", "A")
        assert state is not None
        assert state.retired_at == stored
        subjects = [retired.subject(name) for name in SUBJECTS] + [retired.everyone()]
        hidden = [*new_ids, *(retired.ids[i.key] for i in RETIRED)]
        for subject in subjects:
            shown = await _visible(conn, retired, subject, hidden)
            assert shown == set(), f"new item {branch}: retired content visible"
        assert await _visible(conn, retired, retired.everyone(), [retired.ids["br"]])


async def test_decision_in_retiring_transaction(retired: Corpus) -> None:
    ids = [retired.ids[i.key] for i in ITEMS]
    alice = retired.subject("alice")
    hidden = {retired.ids[i.key] for i in RETIRED}
    async with await _connect(retired.url, autocommit=False) as conn:
        assert hidden <= await _visible(conn, retired, alice, ids)
        await collection_states.retire(conn, retired.collections["A"])
        shown = await _visible(conn, retired, alice, ids)
        assert not shown & hidden
        assert shown == {retired.ids[i.key] for i in LIVE}
        await conn.rollback()
    async with await _connect(retired.url) as conn:
        assert hidden <= await _visible(conn, retired, alice, ids)


async def _scalar(conn: AConn, query: bytes, params: tuple[Any, ...] = ()) -> Any:
    row = await (await conn.execute(query, params)).fetchone()
    assert row is not None
    return row[0]


async def test_missing_collection_row_reads_retired(empty_database_url: str) -> None:
    upgrade(MIGRATIONS, empty_database_url)
    async with await _connect(empty_database_url) as conn:
        await conn.execute(b"ALTER TABLE assets DROP CONSTRAINT assets_collection_fk")
        source = await _scalar(
            conn,
            b"INSERT INTO sources (name, connector_type) VALUES ('orphan-src', 'fk') RETURNING id",
        )
        made = {}
        for key, collection in (("orphan", uuid.uuid4()), ("loose", None)):
            asset_id = await _scalar(
                conn,
                b"INSERT INTO assets (source_id, collection_id, external_id, path) "
                b"VALUES (%s, %s, %s, %s) RETURNING id",
                (source, collection, f"{key}-1", f"docs/{key}.txt"),
            )
            read_at = datetime.now(UTC) - timedelta(seconds=5)
            await evidence.record(conn, asset_id, "known", ["public"], read_at)
            made[key] = asset_id
        ids = list(made.values())
        facts = {f.asset_id: f.deleted for f in await evaluator.facts_for(conn, ids)}
        assert facts == {made["orphan"]: True, made["loose"]: False}
        subject = Subject("user", "alice", [parse_principal("fk:group/readers")])
        scope = EffectiveScope(frozenset({source}), subject.principals, narrowed=False)
        orphan = await evaluator.decide(conn, subject, scope, made["orphan"], freshness=FRESHNESS)
        loose = await evaluator.decide(conn, subject, scope, made["loose"], freshness=FRESHNESS)
        assert not orphan.visible
        assert loose.visible
        shown = await evaluator.visible(conn, subject, scope, ids, freshness=FRESHNESS)
        assert shown == {made["loose"]}
