"""``GET /read`` of a large document from its parts (M10-15): which of the two stored forms is read,
and that a place, a piece and an older revision are right. Real PostgreSQL and S3, the parts made by
the real ``extract`` job. Synthetic data only. The numbers in the docstrings are the acceptance
criteria of ``docs/work/M10-15.md``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest

from brain.core.s3_content_store import S3ContentStore
from brain.extraction import (
    Document,
    Element,
    PageAnchor,
    PartFailure,
    SheetAnchor,
    anchor_text,
    excerpt_at,
    parts_calc,
)
from tests.api.item_support import Item, ItemWorld, item_world
from tests.api.parts_support import (
    LIMIT,
    MIDDLE,
    PARTS_OVER,
    TEXT_PART,
    WHOLE_UP_TO,
    Given,
    forget,
    large,
    other_format,
    pages,
    parts,
    record,
    result_hash,
    result_size,
    text_of,
)
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


# ---- 2: which of the two is read -----------------------------------------------------------------

PARTS, RESULT, NOTHING = "the parts alone", "the whole result alone", "nothing"
Change = Callable[[ItemWorld, Item], Awaitable[None]]


async def keep(w: ItemWorld, item: Item) -> None:
    """The set stays as the job made it."""


WHICH: dict[str, tuple[int, Change, str]] = {
    "1 MiB, with a set": (PARTS_OVER, keep, RESULT),
    "1 MiB, without": (PARTS_OVER, forget, RESULT),
    "a byte over 1 MiB, with a set": (PARTS_OVER + 1, keep, PARTS),
    "a byte over 1 MiB, without": (PARTS_OVER + 1, forget, RESULT),
    "a byte over 1 MiB, of another format": (PARTS_OVER + 1, other_format, RESULT),
    "2 MiB, with a set": (WHOLE_UP_TO, keep, PARTS),
    "2 MiB, without": (WHOLE_UP_TO, forget, RESULT),
    "2 MiB, of another format": (WHOLE_UP_TO, other_format, RESULT),
    "a byte over 2 MiB, with a set": (WHOLE_UP_TO + 1, keep, PARTS),
    "a byte over 2 MiB, without": (WHOLE_UP_TO + 1, forget, NOTHING),
    "a byte over 2 MiB, of another format": (WHOLE_UP_TO + 1, other_format, NOTHING),
}


@pytest.mark.parametrize(("size", "change", "read"), WHICH.values(), ids=WHICH)
async def test_which_stored_form_is_read(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch, size: int, change: Change, read: str
) -> None:
    """2: the whole, and a page. A result of 1 MiB gets no set from the job; one is made here with
    a lower bound, to show that it is not asked for."""
    document = pages(size)
    with monkeypatch.context() as patch:
        patch.setattr(parts_calc, "PARTS_FROM_BYTES", PARTS_OVER - 1)
        item = await large(w, document)
    assert (await parts(w, item))["text"]
    await change(w, item)
    whole, own = await result_hash(w, item), await parts(w, item)
    sent = record(w)
    for params in ({"limit": str(LIMIT)}, {"range": "page=200-203"}):
        w.store.gets.clear()
        sent.clear()

        body = await w.body(item, **params)

        asked = set(w.store.gets)
        assert ("extraction_parts" in sent.tables()) == (size > PARTS_OVER)
        if read == NOTHING:
            assert (body["status"], asked) == ("too_large", set())
            assert body["results"][0]["citation"]["link"] is not None
            continue
        assert body["status"] == "ok"
        anchor = PageAnchor(200, 203) if "range" in params else None
        want = excerpt_at(document, anchor, limit=int(params.get("limit", "20000")))
        assert want is not None
        assert (body["results"][0]["content"], body["next"]) == (want.text, want.next)
        if read == RESULT:
            assert w.store.gets == [whole]
        else:
            assert asked <= {*own["text"], *own["elements"]}
            assert asked & {*own["elements"]} == ({*own["elements"]} if anchor else set())


async def lose(w: ItemWorld, s3: S3Env, key: str) -> None:
    await w.extraction.store.delete(key)


async def damage(w: ItemWorld, s3: S3Env, key: str) -> None:
    s3.backdoor.overwrite(key, b"damaged")


async def drop_row(w: ItemWorld, s3: S3Env, key: str) -> None:
    await w.execute("DELETE FROM extraction_parts WHERE part_hash = %s", key)


@pytest.mark.parametrize("spoil", [lose, damage, drop_row])
@pytest.mark.parametrize("kind", ["text", "elements"])
async def test_a_set_that_is_not_whole_is_not_ready(
    w: ItemWorld, s3_env: S3Env, spoil: Any, kind: str
) -> None:
    """2: the whole result is sound and under 2 MiB, and is not asked for."""
    item = await large(w, pages(MIDDLE))
    whole, own = await result_hash(w, item), await parts(w, item)
    await spoil(w, s3_env, own[kind][0])
    w.store.gets.clear()

    # Page 1 needs the first part of each kind; the whole needs the first of the text.
    asked = [{"range": "page=1"}] if kind == "elements" else [{"range": "page=1"}, {}]
    for params in asked:
        assert (await w.body(item, **params))["status"] == "not_ready"

    assert whole not in w.store.gets
    await forget(w, item)
    assert (await w.body(item, range="page=1"))["status"] == "ok"
    assert w.store.gets[-1] == whole


async def test_a_place_that_is_not_there_is_answered_from_the_parts(w: ItemWorld) -> None:
    """2: ``no_such_range``, without the whole result: a page past the end, an anchor of another
    kind, and an offset past the end of the text and of a place."""
    document = pages(MIDDLE)
    item = await large(w, document)
    whole = await result_hash(w, item)
    w.store.gets.clear()
    end = str(len(text_of(document)))
    missing: list[dict[str, str]] = [
        {"range": "page=9999"},
        {"range": "slide=1"},
        {"revision": item.revision, "start": end},
        {"revision": item.revision, "start": "99999999"},
        {"revision": item.revision, "start": "50000", "range": "page=2"},
    ]
    for params in missing:
        assert (await w.body(item, **params))["status"] == "no_such_range", params
    assert whole not in w.store.gets
    # Lines are of the source, which this file has not as text.
    assert (await w.body(item, range="lines=1"))["status"] == "no_such_range"


async def test_a_place_of_more_than_64_parts_is_too_large_and_its_text_is_read(
    w: ItemWorld,
) -> None:
    """Decision 2: by its rows, before anything is loaded, also when the whole result is small
    enough to be read."""
    item = await large(w, pages(MIDDLE))
    ((extraction,),) = await w.extraction.rows(
        "SELECT extraction_id FROM revision_extractions WHERE revision_id = %s", item.revision_id
    )
    (part, *_) = (await parts(w, item))["elements"]
    await w.execute(
        "INSERT INTO extraction_parts "
        "SELECT %s, 'failures', n, 1, %s FROM generate_series(0, 63) n",
        extraction,
        part,
    )
    w.store.gets.clear()

    body = await w.body(item, range="page=1")

    assert (body["status"], w.store.gets) == ("too_large", [])


# ---- the same text -------------------------------------------------------------------------------


async def test_every_piece_and_place_is_that_of_the_document(w: ItemWorld) -> None:
    """1 and 9: with characters that are not ASCII, over the cuts between the parts, and with more
    failures than an answer lists; counted at the store."""
    document = pages(WHOLE_UP_TO + 300_000, failures=150)
    item = await large(w, document)
    whole, own = await result_hash(w, item), await parts(w, item)
    text = text_of(document)
    assert len(own["text"]) == len(text) // TEXT_PART + 1 > 20

    for limit in (LIMIT, 77_777):
        w.store.gets.clear()
        found = await w.pieces(item, limit)
        assert "".join(found) == text
        # Each piece touches two parts of the text, or three, and the failures that it lists.
        assert len(w.store.gets) <= len(found) * 4
    assert whole not in w.store.gets

    body = await w.body(item, limit="10")
    assert [one["anchor"] for one in body["missing"]] == [
        anchor_text(failure.anchor) for failure in document.part_failures[:100]
    ]
    pages_there = len(document.elements)
    cut = next(n for n, _ in enumerate(document.elements) if ends(document, n) > TEXT_PART) + 1
    for first, last in ((1, 1), (cut, cut), (cut - 2, cut + 2), (pages_there - 1, pages_there + 9)):
        w.store.gets.clear()
        anchor = PageAnchor(first, last)
        want = excerpt_at(document, anchor, limit=LIMIT)
        assert want is not None
        body = await w.body(item, range=anchor_text(anchor), limit=str(LIMIT))
        (result,) = body["results"]
        assert want.anchor is not None
        assert result["content"] == want.text
        assert result["citation"]["anchor"] == anchor_text(want.anchor)
        assert body["next"] == want.next
        assert len(body["missing"]) == len(want.failures)
        assert result["citation"]["revision_id"] == str(item.revision_id)
        assert whole not in w.store.gets
        assert len(set(w.store.gets) & {*own["text"]}) <= 2


def ends(document: Document, number: int) -> int:
    """Where the text of the element ``number`` ends in the text of the document."""
    return len(text_of(Document(document.layout, document.elements[: number + 1])))


async def test_a_place_of_many_elements_apart_is_given_in_short_pieces(w: ItemWorld) -> None:
    """9: a column of a sheet that lies in more than eight text parts: at most eight are loaded for
    a piece, which is shorter than asked for, and the pieces join to the text of the place."""
    cells = tuple(
        Element(
            "sheet",
            SheetAnchor("S", row, column, row, column),
            None,
            "",
            rows=((f"r{row}c{column} " + "word " * (4 if column == 1 else 400),),),
        )
        for row in range(1, 701)
        for column in (1, 2)
    )
    document = Document("sheets", cells)
    assert result_size(document) > PARTS_OVER
    item = await large(w, document)
    own = await parts(w, item)
    assert len(own["text"]) > 12
    column = SheetAnchor("S", 1, 1, 700, 1)
    want = excerpt_at(document, column, limit=LIMIT)
    assert want is not None
    assert want.next is None

    w.store.gets.clear()
    first = await w.body(item, range=anchor_text(column), limit=str(LIMIT))
    assert first["next"] is not None
    assert len(set(w.store.gets) & {*own["text"]}) == 8
    found = await w.pieces(item, LIMIT, range=anchor_text(column))

    assert len(found) == 2
    assert "".join(found) == want.text


# ---- 6: an older revision ------------------------------------------------------------------------


async def test_an_older_revision_is_read_from_its_own_parts(w: ItemWorld) -> None:
    """6: both have the same number of parts of each kind, and the same places."""
    documents = {word: pages(MIDDLE, word) for word in ("olds", "news")}
    items = {
        word: await large(w, document, name="twice", content=word.encode(), revision=word)
        for word, document in documents.items()
    }
    assert items["olds"].asset == items["news"].asset
    own = {word: await parts(w, item) for word, item in items.items()}
    assert [len(own["olds"][kind]) for kind in own["olds"]] == [
        len(own["news"][kind]) for kind in own["news"]
    ]
    for word, other in (("olds", "news"), ("news", "olds")):
        w.store.gets.clear()
        found = await w.pieces(items[word], LIMIT, revision=word)
        assert "".join(found) == text_of(documents[word])
        body = await w.body(items[word], revision=word, range="page=7")
        assert body["results"][0]["content"].startswith(f"{word}7x0 ")
        assert body["results"][0]["citation"]["revision"] == word
        assert not set(w.store.gets) & {h for kind in own[other].values() for h in kind}
    current = await w.body(items["news"], range="page=7")
    assert current["results"][0]["content"].startswith("news7x0 ")


async def test_the_job_makes_the_parts_that_are_read(w: ItemWorld) -> None:
    """2: an old result is ``too_large`` until the next run of its source, which makes no adapter
    run; a small one gets no parts."""
    document = pages(WHOLE_UP_TO + 1)
    item = await large(w, document)
    small = await large(w, Document("paged", (), (PartFailure(PageAnchor(1, 1), "unreadable"),)))
    assert await parts(w, small) == {"text": [], "elements": [], "failures": []}
    await forget(w, item)
    assert (await w.body(item))["status"] == "too_large"
    idle = Given({})
    await w.extract(None, idle)
    assert idle.calls == []
    assert (await w.body(item))["status"] == "ok"
