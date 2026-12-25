"""A lost extraction result is noticed when it is indexed, and made again (M12-92).

Real PostgreSQL, OpenSearch and object store, with the real extract and index jobs and the bucket
check. Synthetic data only.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import purge
from brain.core.content_purge import blob_cutoff, purge_blobs
from brain.core.content_store import ContentStoreUnavailable
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import extraction_store
from brain.extraction.extraction_purge import purge_records
from brain.extraction.records import EXTRACTION_MEDIA_TYPE
from brain.operations.database_grants_policy import Role
from brain.permissions import collection_states
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.extraction.job_support import Adapter, document
from tests.operations.database_role_support import granted_database, role_set
from tests.search import rebuild_support, reindex_support
from tests.search.lost_support import LostWorld
from tests.search.support import PLAIN, Connections

pytestmark = pytest.mark.anyio

RECORD = "extraction_result_lost"


@pytest.fixture
async def lost(tmp_path: Path) -> AsyncIterator[LostWorld]:
    with temporary_database(services.database_url()) as url:
        world = LostWorld(url, tmp_path / "secrets")
        try:
            yield world
        finally:
            world.backdoor.drop_bucket()
            await world.drop_indexes()


def records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == RECORD]


async def one(world: LostWorld, word: str = "heron") -> tuple[UUID, UUID, str]:
    """A source with one extracted item that no index job has seen: source, asset, result."""
    source = await world.source()
    asset = await world.item(source, "a", word)
    return source, asset, await world.result_hash(asset)


# --- criteria 1, 2 and 9: the loss heals by itself ----------------------------------------------


@pytest.mark.parametrize("how", ["gone", "damaged"])
async def test_a_lost_result_heals_with_the_next_run(
    lost: LostWorld, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    source, asset, result = await one(lost)
    lost.remove(result) if how == "gone" else lost.damage(result)
    caplog.set_level(logging.INFO)

    await lost.run(source)

    (only,) = (await lost.documents()).values()
    assert (only["title"], only["body"]) == ("title of a", "")
    assert "extraction_id" not in only
    entry = (await lost.entries())[asset]
    assert (entry["link_outcome"], entry["extraction_id"]) == (None, None)
    assert await lost.selections() == {asset: extraction_store.LOST}
    (warned,) = records(caplog)
    assert warned.levelno == logging.WARNING
    revision = (await lost.rows("SELECT current_revision_id FROM assets"))[0][0]
    record = (await lost.rows("SELECT id FROM extractions"))[0][0]
    assert warned.__dict__["fields"] == {"revision_id": str(revision), "extraction_id": str(record)}
    said = " ".join(f"{r.getMessage()} {r.__dict__.get('fields')}" for r in caplog.records)
    for secret in ("heron", "title of", result, await lost.source_hash(asset), "not what was"):
        assert secret not in said

    await lost.heal(source)

    assert await lost.found("heron") == {str(asset)}
    assert await lost.complete(asset)
    assert len(lost.adapter.calls) == 2


async def test_the_entry_stays_pending_until_the_repair(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    lost.remove(result)
    await lost.run(source)
    report = await rebuild_support.check(lost)
    assert (report.state, report.pending) == ("pending", 1)
    await lost.run(source)  # no extraction yet: looked at again, nothing made
    assert (await lost.entries())[asset]["extraction_id"] is None
    assert len(lost.adapter.calls) == 1


async def test_the_loss_heals_after_the_bucket_check(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    lost.remove(result)
    await lost.run(source)
    await lost.age(result)

    report = await lost.bucket_check()

    assert (report.refused, report.counts.lost_results) == ((), 1)
    assert result not in await lost.ledger()
    await lost.heal(source)
    assert await lost.found("heron") == {str(asset)}
    assert await lost.complete(asset)


# --- criterion 3: an item that came back --------------------------------------------------------


class NoAnswer(S3ContentStore):
    """The purge gets no answer to its one delete of ``held`` (M12-29 decision 4)."""

    held = ""

    async def delete(
        self, content_hash: str, conn: psycopg.AsyncConnection[Any] | None = None
    ) -> None:
        if content_hash == self.held:
            raise ContentStoreUnavailable
        await super().delete(content_hash, conn)


async def purge_of(world: LostWorld, asset: UUID, store: S3ContentStore) -> None:
    """The content of a deleted item, its records and its blobs."""
    async with world.connect() as conn:
        await conn.set_autocommit(True)
        cursor = await conn.execute("SELECT now()")
        row = await cursor.fetchone()
        assert row is not None
        now = row[0]
        async with conn.transaction():
            await purge.purge_items(conn, await purge.still_due(conn, [asset], now))
        await purge_records(conn, blob_cutoff(now))
        with pytest.raises(ContentStoreUnavailable):
            await purge_blobs(conn, store, blob_cutoff(now))


async def test_an_item_that_came_back_after_a_late_delete_heals(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    await lost.run(source)
    await lost.delete(source, "a")
    await lost.run(source)
    for content_hash in await lost.ledger():
        await lost.age(content_hash)
    late = NoAnswer(lost.store_settings(lost.bucket), lambda: lost.connect())
    late.held = result
    await purge_of(lost, asset, late)
    assert await lost.rows("SELECT count(*) FROM extractions") == [(0,)]

    again = await lost.item(source, "a", "heron")
    assert await lost.result_hash(again) == result
    lost.remove(result)  # the purge's request lands now, after the put

    await lost.run(source)
    assert await lost.found("heron") == set()
    await lost.heal(source)
    assert await lost.found("heron") == {str(again)}
    assert await lost.complete(again)


# --- criterion 4: the other cases stay ----------------------------------------------------------


async def test_other_items_without_text_are_done_as_before(
    lost: LostWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source = await lost.source()
    broken = await lost.item(source, "broken", "heron")
    empty = await lost.item(source, "empty", "")
    content_hash = await lost.source_hash(broken)
    # A result that is there, matches its hash and does not decode.
    junk = await lost.blobs.put(b"not a result", EXTRACTION_MEDIA_TYPE)
    await lost.execute(
        "UPDATE extractions SET result_hash = %s WHERE content_hash = %s",
        junk.content_hash,
        content_hash,
    )
    plain = await lost.item(source, "no-extractor", "plain", extracted=False)
    await lost.execute(
        "UPDATE asset_revisions SET media_type = 'application/x-nothing' WHERE asset_id = %s", plain
    )
    await lost.extract(source)
    waiting = await lost.item(source, "waiting", "later", extracted=False)
    caplog.set_level(logging.INFO)

    await lost.run(source)

    assert records(caplog) == []
    documents = {document["asset_id"]: document for document in (await lost.documents()).values()}
    assert {d["body"] for d in documents.values()} == {""}
    entries = await lost.entries()
    assert [entries[a]["link_outcome"] for a in (broken, empty, plain, waiting)] == [
        "extracted",
        "extracted",
        "no_extractor",
        None,
    ]
    assert all("extraction_id" in documents[str(asset)] for asset in (broken, empty))
    assert extraction_store.LOST not in (await lost.selections()).values()


async def test_a_store_that_does_not_answer_fails_the_job_and_marks_nothing(
    lost: LostWorld,
) -> None:
    source, _, _ = await one(lost)
    lost.blobs = lost.store_of(lost.bucket, "http://127.0.0.1:1")
    with pytest.raises(ContentStoreUnavailable):
        await lost.run(source)
    assert extraction_store.LOST not in (await lost.selections()).values()
    assert await lost.entries() == {}


# --- criterion 5: the mark ----------------------------------------------------------------------


async def test_the_mark_leaves_a_link_that_names_another_record(lost: LostWorld) -> None:
    _, asset, _ = await one(lost)
    revision, record = (
        await lost.rows("SELECT revision_id, extraction_id FROM revision_extractions")
    )[0]
    before = await lost.selections()
    async with lost.connect() as conn:
        await extraction_store.mark_lost(conn, revision, uuid4())
    assert await lost.selections() == before
    async with lost.connect() as conn:
        await extraction_store.mark_lost(conn, revision, record)
    assert await lost.selections() == {asset: extraction_store.LOST}


async def test_a_marked_revision_with_a_new_adapter_gets_a_new_record(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    lost.remove(result)
    await lost.run(source)
    lost.adapter = Adapter(version="2")

    await lost.heal(source)

    assert await lost.rows("SELECT count(*) FROM extractions") == [(2,)]
    assert await lost.found("heron") == {str(asset)}
    assert await lost.result_hash(asset) != result


async def test_two_items_with_one_record_are_repaired_by_one_run(lost: LostWorld) -> None:
    source = await lost.source()
    first = await lost.item(source, "a", "heron")
    second = await lost.item(source, "b", "heron")
    assert len(lost.adapter.calls) == 1
    lost.remove(await lost.result_hash(first))
    await lost.run(source)
    assert set((await lost.selections()).values()) == {extraction_store.LOST}

    await lost.heal(source)

    assert await lost.found("heron") == {str(first), str(second)}
    assert len(lost.adapter.calls) == 2


async def test_a_result_that_cannot_be_made_again_starts_nothing(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    lost.remove(result)
    await lost.run(source)
    # The same version gives other text now: the recorded result cannot be had.
    await lost.execute("UPDATE extractions SET result_hash = %s", "0" * 64)
    for attempts in (1, 2, 3):
        await lost.extract(source)
        rows = await lost.rows("SELECT reason, attempts FROM extraction_stalls")
        assert rows == [("result_not_reproduced", attempts)]
        await lost.run(source)
    assert len(lost.adapter.calls) == 4  # once in each run of the job, as any stall
    assert await lost.rows("SELECT count(*) FROM jobs") == [(0,)]
    assert await lost.rows("SELECT count(*) FROM extractions") == [(1,)]
    assert await lost.found("heron") == set()
    assert (await lost.entries())[asset]["extraction_id"] is None


@pytest.mark.parametrize("gone", ["deleted", "hidden", "purged"])
async def test_the_text_of_an_item_that_left_does_not_come_back(lost: LostWorld, gone: str) -> None:
    source = await lost.source()
    collection = await lost.collection(source)
    asset = await lost.item(source, "a", "heron", collection=collection)
    result = await lost.result_hash(asset)
    lost.remove(result)
    await lost.run(source)
    if gone == "hidden":  # what `brain.permissions` leaves out of the index: a retired collection
        async with lost.connect() as conn:
            await collection_states.retire(conn, collection)
    else:
        await lost.delete(source, "a")
        await lost.run(source)
    if gone == "purged":
        for content_hash in await lost.ledger():
            await lost.age(content_hash)
        async with lost.connect() as conn:
            await conn.set_autocommit(True)
            row = await (await conn.execute("SELECT now()")).fetchone()
            assert row is not None
            async with conn.transaction():
                await purge.purge_items(conn, await purge.still_due(conn, [asset], row[0]))
            await purge_records(conn, blob_cutoff(row[0]))
            await purge_blobs(conn, lost.blobs, blob_cutoff(row[0]))

    await lost.heal(source)
    await lost.heal(source)

    assert await lost.found("heron") == set()
    assert await lost.documents() == {}
    if gone != "hidden":
        assert not lost.backdoor.keys(result)


# --- criterion 6: the source is gone too --------------------------------------------------------


async def test_a_source_that_is_gone_too_stalls_and_heals_when_it_is_back(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    original = await lost.source_hash(asset)
    lost.remove(result)
    lost.remove(original)

    await lost.run(source)
    await lost.heal(source)

    assert await lost.rows("SELECT reason FROM extraction_stalls") == [("blob_missing",)]
    assert await lost.found("heron") == set()
    await lost.blobs.put(document("heron"), PLAIN)
    await lost.heal(source)
    assert await lost.found("heron") == {str(asset)}
    assert await lost.rows("SELECT count(*) FROM extraction_stalls") == [(0,)]


# --- criterion 7: a rebuild and a reindex -------------------------------------------------------


async def test_a_rebuild_as_the_operator_does_not_mark_and_the_worker_heals(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with role_set() as roles, granted_database(roles) as url:
        world = LostWorld(url, tmp_path / "secrets")
        try:
            source, asset, result = await one(world)
            await world.run(source)
            world.remove(result)
            before = await world.selections()
            await world.execute("DELETE FROM search_index_entries")
            caplog.set_level(logging.INFO)
            world.connect = Connections(roles.url(url, Role.OPERATOR))

            report = await rebuild_support.rebuild(world)

            assert (report.catch_up_failed, report.sources) == (0, 1)
            assert records(caplog)  # the rebuild and its catch-up met it
            world.connect = Connections(url)
            assert await world.selections() == before
            checked = await rebuild_support.check(world)
            assert (checked.state, checked.pending) == ("pending", 1)

            world.connect = Connections(roles.url(url, Role.WORKER))
            await world.run(source)
            await world.heal(source)

            world.connect = Connections(url)
            assert await world.found("heron") == {str(asset)}
            assert await world.complete(asset)
        finally:
            world.connect = Connections(url)
            world.backdoor.drop_bucket()
            await world.drop_indexes()


async def test_a_reindex_marks_as_the_index_job_does(lost: LostWorld) -> None:
    source, asset, result = await one(lost)
    await lost.run(source)
    lost.remove(result)

    await reindex_support.reindex(lost, source)

    assert await lost.selections() == {asset: extraction_store.LOST}
    await lost.heal(source)
    assert await lost.found("heron") == {str(asset)}


# --- criterion 8: a wrong bucket ----------------------------------------------------------------


async def test_a_wrong_bucket_deletes_no_row_and_ends_when_it_is_right(lost: LostWorld) -> None:
    source = await lost.source()
    first = await lost.item(source, "a", "heron")
    second = await lost.item(source, "b", "egret")
    ledger = await lost.ledger()
    empty = lost.store_of(f"{lost.bucket}-empty")
    await empty.ensure_bucket()
    right, lost.blobs = lost.blobs, empty
    try:
        await lost.run(source)
        await lost.extract(source)
        assert await lost.ledger() == ledger
        assert set((await lost.selections()).values()) == {extraction_store.LOST}
    finally:
        lost.client.delete_bucket(Bucket=f"{lost.bucket}-empty")
        lost.blobs = right

    await lost.heal(source)

    assert await lost.found("heron") == {str(first)}
    assert await lost.found("egret") == {str(second)}
    assert len(lost.adapter.calls) == 2  # the results were there: none was made again
