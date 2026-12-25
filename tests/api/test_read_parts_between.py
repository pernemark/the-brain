"""What changes between two pieces of one document, and while one is read (M10-15 criteria 3 and 4):
every request decides anew, and no piece has a hole or text of another revision. Real PostgreSQL and
S3, the parts made by the real ``extract`` job. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from brain.core import content_purge
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import Document, PageAnchor, excerpt_at
from brain.extraction.extraction_purge import purge_records
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.item_support import OTHERS, READERS, Item, ItemWorld, checked, item_world
from tests.api.parts_support import (
    LIMIT,
    MIDDLE,
    WHOLE_UP_TO,
    Act,
    Acting,
    forget,
    large,
    other_format,
    pages,
    parts,
    record,
    recorded,
    remake,
    result_hash,
    text_of,
)
from tests.api.read_support import NOT_FOUND_BODY
from tests.api.run_support import raw
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio

NEVER = UUID("00000000-0000-4000-8000-00000000dead")
PLACE = {"range": "page=10-300"}  # more than one piece of 100,000 characters


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


# ---- 3: a decision for every piece ---------------------------------------------------------------

SOURCE = "WHERE id = (SELECT source_id FROM assets WHERE id = %s)"
COLLECTION = "WHERE id = (SELECT collection_id FROM assets WHERE id = %s)"
SQL: dict[str, tuple[str, str]] = {
    "the item is deleted": (
        "UPDATE assets SET deleted_at = now() WHERE id = %s",
        "UPDATE assets SET deleted_at = NULL WHERE id = %s",
    ),
    "its collection is retired": (
        f"UPDATE collections SET retired_at = now() {COLLECTION}",
        f"UPDATE collections SET retired_at = NULL {COLLECTION}",
    ),
    "its source is switched off": (
        f"UPDATE sources SET enabled = false {SOURCE}",
        f"UPDATE sources SET enabled = true {SOURCE}",
    ),
    "it loses its link": (
        "WITH a AS (UPDATE assets SET canonical_url = NULL WHERE id = %s RETURNING id) "
        "UPDATE asset_revisions r SET canonical_url = NULL FROM a WHERE r.asset_id = a.id",
        "WITH a AS (UPDATE assets SET canonical_url = 'https://example.test/item' WHERE id = %s "
        "RETURNING id) UPDATE asset_revisions r SET canonical_url = 'https://example.test/item' "
        "FROM a WHERE r.asset_id = a.id",
    ),
}
OLD = "the evidence becomes too old"
EVIDENCE = ("the evidence is narrowed", "it becomes unknown")
LEFT = "the caller leaves the group"


def window(w: ItemWorld, seconds: int) -> None:
    """How old evidence may be from now on."""
    state = w.reads.app.state
    state.run_reads = dataclasses.replace(state.run_reads, freshness=Freshness(seconds))


async def hide(w: ItemWorld, item: Item, change: str) -> None:
    if change in SQL:
        await w.execute(SQL[change][0], item.asset)
    elif change == "the evidence is narrowed":
        await w.grant(item.asset, OTHERS)
    elif change == "it becomes unknown":
        await w.grant(item.asset, status="unknown")
    elif change == OLD:
        window(w, 3600)
    else:
        w.reads.configure(mapping_provider=FakeMappingProvider(direct={"alice": [OTHERS]}))


async def show(w: ItemWorld, item: Item, change: str) -> None:
    if change in SQL:
        await w.execute(SQL[change][1], item.asset)
    elif change in EVIDENCE:
        await w.grant(item.asset, READERS)
    elif change == OLD:
        window(w, 86_400)
    else:
        w.reads.configure(mapping_provider=FakeMappingProvider(direct={"alice": [READERS]}))


async def test_the_next_piece_is_decided_anew(w: ItemWorld) -> None:
    """3: whatever hides the item between two pieces, the next is the 404 of an item that never
    existed, byte for byte, and asks neither an extraction table nor the store. When it is undone
    the text goes on."""
    document = pages(WHOLE_UP_TO + 1)
    async with w.extraction.connect() as conn:
        ((collection,),) = await (
            await conn.execute(
                "INSERT INTO collections (source_id, external_id, name) VALUES (%s, 'c', 'c') "
                "RETURNING id",
                (w.source,),
            )
        ).fetchall()
    item = await large(w, document, collection=collection, age=timedelta(hours=2))
    window(w, 86_400)
    text = text_of(document)
    place = excerpt_at(document, PageAnchor(10, 300), limit=1_000_000)
    assert place is not None
    sent = record(w)
    for change in (OLD, *EVIDENCE, LEFT, *SQL):
        for params, expected in (({}, text), (PLACE, place.text)):
            first = await w.body(item, limit=str(LIMIT), **params)
            (result,) = first["results"]
            onward = {
                "revision": result["citation"]["revision"],
                "start": str(first["next"]),
                "limit": str(LIMIT),
                **params,
            }
            await hide(w, item, change)
            sent.clear()
            w.store.gets.clear()

            gone = await w.get(item.asset, **onward)

            assert sent.tables() == set(), change
            assert w.store.gets == [], change
            assert (gone.status_code, gone.content) == (404, NOT_FOUND_BODY), change
            assert raw(gone) == raw(await w.get(NEVER, **onward)), change
            await show(w, item, change)
            sent.clear()
            second = await w.body(item, **onward)
            assert (
                result["content"] + second["results"][0]["content"]
                == (expected[: first["next"] + len(second["results"][0]["content"])])
            )
            assert sent.tables() >= {"extraction_parts"}


# ---- 4: during a request -------------------------------------------------------------------------


async def purge(w: ItemWorld, item: Item) -> None:
    """The item's rows go as the purge of the catalog takes them; the records and the blobs by the
    purge itself, with its waiting time over."""
    for sql in (
        "UPDATE assets SET deleted_at = now(), current_revision_id = NULL, "
        "current_evidence_id = NULL WHERE id = %s",
        "DELETE FROM coverage_items WHERE asset_id = %s",
        "DELETE FROM permission_evidence WHERE asset_id = %s",
        "DELETE FROM revision_extractions WHERE revision_id IN "
        "(SELECT id FROM asset_revisions WHERE asset_id = %s)",
        "DELETE FROM asset_revisions WHERE asset_id = %s",
    ):
        await w.execute(sql, item.asset)
    later = datetime.now(UTC) + timedelta(days=2)
    async with await psycopg.AsyncConnection.connect(
        w.extraction.connect.url, autocommit=True
    ) as conn:
        assert await purge_records(conn, later) == 1
        assert await content_purge.purge_blobs(conn, w.extraction.store, later) > 3


def after_the_decision(w: ItemWorld, act: Act) -> None:
    """As the request turns to the extraction tables for the first time."""
    done: list[bool] = []

    async def before(statement: str) -> None:
        if "content_objects" in statement and not done:
            done.append(True)
            await act()

    w.factory.inner, _ = recorded(w.extraction.connect.url, before)


def between_two_parts(w: ItemWorld, act: Act) -> None:
    """As the second blob of the request is asked for."""
    w.store.inner = Acting(w.store.inner, 2, act)


@pytest.mark.parametrize("params", [{}, PLACE], ids=["whole", "place"])
@pytest.mark.parametrize("barrier", [after_the_decision, between_two_parts])
@pytest.mark.parametrize("change", ["revoked", "purged"])
async def test_a_change_during_a_request(
    w: ItemWorld, params: dict[str, str], barrier: object, change: str
) -> None:
    """4: a revocation shows in the next answer and not in this one; a purge takes what is not read
    yet, and then there is no text at all."""
    item = await large(w, pages(WHOLE_UP_TO + 1))
    onward = {"revision": item.revision, "start": "50000", "limit": str(LIMIT), **params}
    undisturbed = await w.get(item.asset, **onward)
    assert checked(undisturbed)["status"] == "ok"
    done: list[str] = []

    async def act() -> None:
        done.append(change)
        if change == "revoked":
            await w.grant(item.asset, OTHERS)
        else:
            await purge(w, item)

    assert callable(barrier)
    barrier(w, act)

    during = await w.get(item.asset, **onward)

    assert done == [change]
    if change == "revoked":
        assert raw(during) == raw(undisturbed)
    else:
        assert checked(during)["status"] == "not_ready"
    after = await w.get(item.asset, **onward)
    assert (after.status_code, after.content) == (404, NOT_FOUND_BODY)


# ---- 4: between two requests, the set itself -----------------------------------------------------


class Reading:
    """A document read piece by piece, at the revision and offset that the last answer named."""

    def __init__(self, w: ItemWorld, item: Item, document: Document) -> None:
        self.w, self.item = w, item
        self.text = text_of(document)
        self.held = ""
        self.sent: dict[str, str] = {}

    async def piece(self) -> str:
        """The next piece's status; its text goes on where the last one ended."""
        body = await self.w.body(self.item, limit=str(LIMIT), **self.sent)
        if body["status"] == "ok":
            (result,) = body["results"]
            self.held += result["content"]
            assert self.text.startswith(self.held)
            following = len(self.text) if body["next"] is None else body["next"]
            assert following == len(self.held)
            self.sent = {"revision": result["citation"]["revision"], "start": str(following)}
        return str(body["status"])

    async def rest(self) -> None:
        while len(self.held) < len(self.text):
            assert await self.piece() == "ok"


async def test_the_set_comes_and_goes_in_the_middle_of_a_document(w: ItemWorld) -> None:
    """4: made, its rows deleted, replaced by one of another format and made again, each between
    two pieces of a result under 2 MiB: the pieces join to its text, whichever form each is from."""
    document = pages(MIDDLE)
    item = await large(w, document)
    whole = await result_hash(w, item)
    reading = Reading(w, item, document)
    seen: list[bool] = []  # whether the whole result was read
    await forget(w, item)

    async def nothing() -> None:
        return None

    changes: list[Act] = [
        nothing,
        lambda: remake(w),
        lambda: forget(w, item),
        lambda: remake(w),
        lambda: other_format(w, item),
        lambda: remake(w),
    ]
    for change in changes:
        await change()
        w.store.gets.clear()
        assert await reading.piece() == "ok"
        seen.append(whole in w.store.gets)
        assert (w.store.gets == [whole]) == seen[-1]
    assert seen == [True, False, True, False, True, False]
    await reading.rest()
    assert reading.held == reading.text
    assert (await parts(w, item))["text"]


async def test_over_2_mib_the_text_waits_for_the_set(w: ItemWorld) -> None:
    """4: ``too_large`` while the set is gone or of another format, then it goes on."""
    document = pages(WHOLE_UP_TO + 1)
    item = await large(w, document)
    reading = Reading(w, item, document)
    for away in (forget, other_format):
        assert await reading.piece() == "ok"
        await away(w, item)
        assert await reading.piece() == "too_large"
        await remake(w)
    await reading.rest()
    assert reading.held == reading.text
