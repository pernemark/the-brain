"""``GET /read/{asset_id}`` through ``create_app`` on real PostgreSQL and the real S3 stand-in
(M10-4). Synthetic data only. The numbers in the docstrings are the acceptance criteria of
``docs/work/M10-4.md``. ``alice`` holds ``readers``, ``eve`` holds ``others``.
"""

from __future__ import annotations

import ast
import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.api import read_route
from brain.core.catalog import sources
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import LineAnchor, anchor_text, extraction_for, load_document
from brain.permissions import collection_states
from tests.api.item_support import (
    CAPTURED,
    FAKE,
    OTHERS,
    PLAIN,
    READERS,
    Item,
    ItemWorld,
    checked,
    fake,
    item_world,
)
from tests.api.read_support import INVALID_REQUEST_BODY, NOT_FOUND_BODY
from tests.api.run_support import new_service, raw
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio

NEVER = UUID("00000000-0000-4000-8000-00000000dead")
CANARY = "LEAKCANARYM104"
HASH = re.compile("[0-9a-f]{64}")


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    store = S3ContentStore(s3_env.settings, provider(db_url))
    async with item_world(db_url, store) as made:
        yield made


async def result_key(w: ItemWorld, item: Item) -> str:
    """The blob of the extraction of ``item``."""
    rows = await w.extraction.rows(
        "SELECT e.result_hash FROM revision_extractions l JOIN extractions e "
        "ON e.id = l.extraction_id WHERE l.revision_id = %s",
        item.revision_id,
    )
    return str(rows[0][0])


# ---- 1: the parameters ---------------------------------------------------------------------------


async def test_the_parameters_are_applied(w: ItemWorld) -> None:
    text = "word " * 30_000
    item = await w.item(content=text.encode())
    assert await w.text(item) == text[:20_000]
    assert await w.text(item, limit="1") == "w"
    assert await w.text(item, limit="100000") == text[:100_000]
    assert await w.text(item, start="0", limit="5") == "word "
    sent = {"revision": item.revision, "start": "149999"}
    assert await w.text(item, **sent) == " "
    assert (await w.body(item, **{**sent, "start": "150000"}))["status"] == "no_such_range"
    lined = await w.body(item, range="lines=1", limit="7")
    assert lined["results"][0]["citation"]["anchor"] == "lines=1"
    assert (lined["results"][0]["content"], lined["next"], lined["more"]) == ("word ", 5, True)


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=100001",
        "limit=01",
        "limit=%2B1",
        "limit=",
        "limit=%D9%A1",
        "revision=v&start=-1",
        "revision=v&start=00",
        "start=1",
        "revision=%20",
        "revision=",
        "revision=a%00",
        "revision=" + "x" * 5000,
        "range=%20",
        "range=",
        "range=lines%3D3-2",
        "range=Lines%3D1",
        "range=page%3D01",
        "range=section%3D" + "1" * 5000,
        "limit=1&limit=1",
        "start=0&start=0",
        "revision=v&revision=v",
        "range=page%3D1&range=page%3D1",
        "ref=v",
        "form=",
        "form=source",
        "form=Extracted",
        "form=extracted&form=extracted",
        "form=extracted&limit=0",
    ],
)
async def test_a_malformed_request_is_the_fixed_400_and_reads_nothing(
    db_url: str, query: str
) -> None:
    """Answered before authentication: no token, no connection, no request to the store."""
    async with item_world(db_url) as w:
        borrowed = w.factory.borrowed
        response = await w.reads.get(f"/read/{NEVER}?{query}")
        assert (response.status_code, response.content) == (400, INVALID_REQUEST_BODY)
        assert response.headers["Cache-Control"] == "no-store"
        assert (w.factory.borrowed - borrowed, w.reads.authenticator.calls) == (0, 0)
        assert w.store.gets == []


# ---- 2: the body ---------------------------------------------------------------------------------


async def test_the_whole_body_and_the_same_bytes_twice(w: ItemWorld) -> None:
    item = await w.item("a", b"one\ntwo\n", revision="v1")
    response = await w.get(item.asset, range="lines=2-9")
    assert response.status_code == 200
    assert (
        response.content
        == (
            '{"format":1,"warnings":[],"evidence":"untrusted","results":[{'
            f'"asset":"{item.asset}","source":"{w.source}","path":"docs/a","title":"Title a",'
            '"citation":{"link":"https://example.test/a","revision":"v1",'
            f'"revision_id":"{item.revision_id}","captured_at":"2026-01-02T03:04:05.000006Z",'
            '"anchor":"lines=2"},"warnings":[],"content":"two\\n"}],"more":false,'
            '"status":"ok","next":null,"missing":[]}'
        ).encode()
    )
    assert CAPTURED.microsecond == 6
    assert raw(await w.get(item.asset, range="lines=2-9")) == raw(response)
    assert sorted(response.headers) == [
        "cache-control",
        "content-length",
        "content-type",
        "x-request-id",
    ]


# ---- 5, 6: whole items, pieces and lines ---------------------------------------------------------

ODD = "\ufeffone\r\n\r\n\r\n four \U0001f333\U0001f333\r\n\r\nsix\n\n"


@pytest.mark.parametrize("limit", [1, 3, 17, 100])
async def test_the_pieces_of_a_text_join_to_all_of_it(w: ItemWorld, limit: int) -> None:
    """5: blank lines, CRLF, a byte order mark, an emoji at a cut."""
    item = await w.item(content=ODD.encode())
    made = await w.pieces(item, limit)
    assert "".join(made) == ODD[1:]
    assert all(0 < len(piece) <= limit for piece in made)
    lines = await w.pieces(item, limit, range="lines=3-4")
    assert "".join(lines) == "\r\n four \U0001f333\U0001f333\r\n"


async def test_a_later_piece_comes_from_the_revision_of_the_first(w: ItemWorld) -> None:
    """5: a new revision between two pieces changes nothing."""
    first = await w.item("a", b"old text of the item")
    body = await w.body(first, limit="4")
    await w.item("a", b"NEW TEXT OF THE ITEM")
    rest = await w.body(first, start=str(body["next"]), revision=first.revision)
    assert rest["results"][0]["content"] == "text of the item"
    assert rest["results"][0]["warnings"] == ["stale"]
    assert await w.text(first) == "NEW TEXT OF THE ITEM"


async def test_a_deck_comes_in_pieces_with_its_notes(w: ItemWorld) -> None:
    """5 and 14: the whole document, notes and missing parts included."""
    deck = fake(
        "layout slides",
        "at slide=1",
        "h1 First",
        "notes Say this",
        "at slide=2",
        "text Shown \U0001f333",
        "lost unsupported",
    )
    item = await w.item("deck", deck, FAKE, extract=True)
    whole = "First\n\nSay this\n\nShown \U0001f333"
    assert await w.text(item) == whole
    made = await w.pieces(item, 6)
    assert "".join(made) == whole
    assert all(0 < len(piece) <= 6 for piece in made)
    assert (await w.body(item))["missing"] == [{"anchor": "slide=2", "reason": "unsupported"}]
    assert (await w.body(item, range="slide=1"))["missing"] == []
    assert await w.text(item, range="slide=1") == "First"
    assert await w.text(item, range="slide=1/notes") == "Say this"


async def test_lines_are_counted_as_the_document_counts_them(w: ItemWorld) -> None:
    """6: only a newline ends a line."""
    text = "a\rb\x0cc\u2028d\x85e\nsecond\n\nfourth"
    item = await w.item(content=text.encode(), extract=True)
    async with w.extraction.connect() as conn:
        record = await extraction_for(conn, item.revision_id)
    assert record is not None
    document = await load_document(w.extraction.store, record)
    assert document is not None
    anchors = [element.anchor for element in document.elements]
    assert anchors == [LineAnchor(1, 2), LineAnchor(4, 4)]
    for element in document.elements:
        given = await w.text(item, range=anchor_text(element.anchor))
        assert given.removesuffix("\n") == element.text


async def test_html_and_markdown_lines_are_the_source(w: ItemWorld) -> None:
    """6: with the markup, before any extraction; the whole page is the extracted text."""
    page = b"<html><body>\n<h1>Pears &amp; plums</h1>\n<p>Keep\ncool.</p>\n</body></html>\n"
    html = await w.item("page", page, "text/html")
    assert await w.text(html, range="lines=2-3") == "<h1>Pears &amp; plums</h1>\n<p>Keep\n"
    assert (await w.body(html))["status"] == "not_ready"
    await w.extract()
    assert await w.text(html, range="lines=2-3") == "<h1>Pears &amp; plums</h1>\n<p>Keep\n"
    assert await w.text(html) == "Pears & plums\n\nKeep cool."
    marked = b"# Pears\n\n*Keep* cool.\n"
    note = await w.item("note", marked, "text/markdown")
    assert await w.text(note) == marked.decode()
    assert await w.text(note, range="lines=3") == "*Keep* cool.\n"


@pytest.mark.parametrize(
    ("content", "media_type", "place", "status", "anchor", "text"),
    [
        (b"", PLAIN, None, "ok", None, ""),
        (b"", PLAIN, "lines=1", "no_such_range", None, None),
        (b"a\nb", PLAIN, "lines=2-9", "ok", "lines=2", "b"),
        (b"a\nb\n", PLAIN, "lines=1-10000000", "ok", "lines=1-2", "a\nb\n"),
        (b"a\nb\n", PLAIN, "lines=3", "no_such_range", None, None),
        (b"a\nb\n", PLAIN, "page=1", "not_ready", None, None),
        (b"%PDF-1.4\n", "application/pdf", "lines=1", "no_such_range", None, None),
        (b"a\x00b\n", "application/octet-stream", "lines=1", "unreadable", None, None),
        (b"a\xe9b\n", "application/octet-stream", "lines=1", "ok", "lines=1", "a\xe9b\n"),
        (b"\xff\xfe\x00", PLAIN, None, "unreadable", None, None),
        (b"a\nb\n", None, "lines=1", "no_such_range", None, None),
    ],
)
async def test_what_the_ends_give(
    w: ItemWorld,
    content: bytes,
    media_type: str | None,
    place: str | None,
    status: str,
    anchor: str | None,
    text: str | None,
) -> None:
    """6."""
    item = await w.item(content=content, media_type=media_type)
    body = await w.body(item, **({} if place is None else {"range": place}))
    (result,) = body["results"]
    assert (body["status"], result["citation"]["anchor"], result["content"]) == (
        status,
        anchor,
        text,
    )


# ---- 7: what cannot be given ---------------------------------------------------------------------

PAGES = fake("layout paged", "at page=1", "text one", "at page=2", "lost unreadable")


async def test_missing_parts_and_no_such_range(w: ItemWorld) -> None:
    item = await w.item("doc", PAGES, FAKE, extract=True)
    lost = [{"anchor": "page=2", "reason": "unreadable"}]
    only = await w.body(item, range="page=2")
    assert (only["status"], only["missing"]) == ("ok", lost)
    assert only["results"][0]["content"] == ""
    assert only["results"][0]["citation"]["anchor"] == "page=2"
    both = await w.body(item, range="page=1-2")
    assert (both["status"], both["missing"]) == ("ok", lost)
    assert both["results"][0]["citation"]["anchor"] == "page=1"
    for place in ("page=3", "slide=1", "sheet=A!A1"):
        assert (await w.body(item, range=place))["status"] == "no_such_range"
    end = {"revision": item.revision, "start": "3"}
    assert (await w.body(item, **end))["status"] == "no_such_range"


async def test_an_item_that_cannot_be_read_says_so_and_not_why(w: ItemWorld) -> None:
    failed = await w.item("failed", b"not the format", FAKE)
    none = await w.item("none", b"zip", "application/zip")
    waiting = {(await w.body(one))["status"] for one in (failed, none)}
    assert waiting == {"not_ready"}
    await w.extract()
    made = [await w.get(one.asset) for one in (failed, none)]
    assert [checked(one)["status"] for one in made] == ["unreadable", "unreadable"]
    assert "corrupt" not in made[0].text


@pytest.mark.parametrize("change", ["gone", "purged", "damaged"])
@pytest.mark.parametrize("media_type", [PLAIN, FAKE])
async def test_a_blob_that_is_gone_or_damaged_is_not_ready(
    w: ItemWorld, s3_env: S3Env, media_type: str, change: str
) -> None:
    """The source blob of a text, the result blob of a document."""
    item = await w.item("doc", PAGES, media_type, extract=True)
    key = item.key if media_type == PLAIN else await result_key(w, item)
    assert (await w.body(item))["status"] == "ok"
    if change == "damaged":
        s3_env.backdoor.overwrite(key, b"other bytes")
    else:
        rows = await w.extraction.rows(
            "SELECT size, media_type FROM content_objects WHERE content_hash = %s", key
        )
        await w.extraction.store.delete(key)
        if change == "gone":  # behind the ledger's back
            await w.execute("INSERT INTO content_objects VALUES (%s, %s, %s)", key, *rows[0])
    assert (await w.body(item))["status"] == "not_ready"


@pytest.mark.parametrize(
    ("media_type", "bound", "other"),
    [
        (PLAIN, "MAX_SOURCE_BYTES", "MAX_RESULT_BYTES"),
        (FAKE, "MAX_RESULT_BYTES", "MAX_SOURCE_BYTES"),
    ],
)
async def test_a_blob_over_the_bound_is_not_asked_for(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch, media_type: str, bound: str, other: str
) -> None:
    item = await w.item("doc", PAGES, media_type, extract=True)
    monkeypatch.setattr(read_route, other, 0)
    key = item.key if media_type == PLAIN else await result_key(w, item)
    [(size,)] = await w.extraction.rows(
        "SELECT size FROM content_objects WHERE content_hash = %s", key
    )
    monkeypatch.setattr(read_route, bound, size)
    assert (await w.body(item))["status"] == "ok"
    assert w.store.gets == [key]
    monkeypatch.setattr(read_route, bound, size - 1)
    assert (await w.body(item))["status"] == "too_large"
    assert w.store.gets == [key]


# ---- 8: one answer for what the run may not see --------------------------------------------------


async def invisible(w: ItemWorld) -> dict[str, tuple[object, str]]:
    """Every reason, each with an existing revision (or one that would be)."""
    found: dict[str, tuple[object, str]] = {}

    async def add(name: str, **options: Any) -> Item:
        item = await w.item(name, f"text of {name}\n".encode(), **options)
        found[name] = (item.asset, item.revision)
        return item

    await add("no grant", groups=(OTHERS,))
    await add("stale evidence", age=timedelta(days=400))
    unknown = await add("unknown evidence")
    await w.grant(unknown.asset, status="unknown")
    missing = await add("no evidence")
    await w.execute("UPDATE assets SET current_evidence_id = NULL WHERE id = %s", missing.asset)
    deleted = await add("deleted")
    await w.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", deleted.asset)
    async with w.extraction.connect() as conn:
        collection = await sources.upsert_collection(conn, w.source, "retired")
    await add("retired collection", collection=collection.id)
    async with w.extraction.connect() as conn:
        await collection_states.retire(conn, collection.id)
    disabled = await w.new_source()
    await add("disabled source", source=disabled)
    await w.execute("UPDATE sources SET enabled = false WHERE id = %s", disabled)
    outside = await w.new_source()
    await add("outside the scope", source=outside)
    await add("no link", linked=False)
    bad = await add("bad link")
    await w.execute("UPDATE assets SET canonical_url = 'not a link' WHERE id = %s", bad.asset)
    found["never"] = (NEVER, "v1")
    found["not an id"] = ("not-a-uuid", "v1")
    return found


async def test_one_404_for_everything_the_run_may_not_see(w: ItemWorld) -> None:
    """With and without a revision, one that exists and one that does not."""
    seen = await w.item("seen")
    names = await invisible(w)
    mine = str(w.source)
    answers: dict[tuple[str, str], Any] = {}
    for name, (asset, revision) in names.items():
        scopes = mine if name != "disabled source" else None
        for which, params in {
            "current": {},
            "existing": {"revision": revision},
            "none such": {"revision": "no-such-revision"},
            "lines": {"range": "lines=1", "revision": revision},
        }.items():
            answers[name, which] = await w.get(asset, sources=scopes, **params)
    expected = raw(answers["never", "current"])
    assert (expected[0], expected[2]) == (404, NOT_FOUND_BODY)
    for case, response in answers.items():
        assert raw(response) == expected, case
    assert w.store.gets == []
    # Not vacuous: an item made the same way is given, and so are these, each without its reason.
    assert checked(await w.get(seen.asset, sources=mine))["status"] == "ok"
    outside, _ = names["outside the scope"]
    assert checked(await w.get(outside))["status"] == "ok"
    assert checked(await w.get(names["no grant"][0], "eve"))["status"] == "ok"
    for name in ("stale evidence", "unknown evidence", "no evidence"):
        asset, _ = names[name]
        assert isinstance(asset, UUID)
        await w.grant(asset, READERS)
        assert checked(await w.get(asset))["status"] == "ok"


async def test_a_source_outside_the_entitlement_is_the_404(w: ItemWorld) -> None:
    """8: a service identity that holds one source of two."""
    other = await w.new_source()
    mine, theirs = await w.item("mine"), await w.item("theirs", source=other)
    async with w.extraction.connect() as conn:
        await new_service(conn, "indexer", [w.source], (READERS,))
    token = w.reads.token("service", "indexer")
    never = await w.get(NEVER, token=token)
    assert (never.status_code, never.content) == (404, NOT_FOUND_BODY)
    for params in ({}, {"revision": theirs.revision}, {"revision": "no-such-revision"}):
        assert raw(await w.get(theirs.asset, token=token, **params)) == raw(never)
    assert w.store.gets == []
    body = checked(await w.get(mine.asset, token=token))
    assert (body["status"], body["warnings"]) == ("ok", ["permission_unverified"])


# ---- 9: one answer for a revision that cannot be read --------------------------------------------


async def test_an_unavailable_revision_is_one_answer(w: ItemWorld) -> None:
    item = await w.item("a", b"old\n", revision="v1")
    for status in ("failed", "denied", "skipped"):
        await w.item("a", revision=f"was-{status}", status=status)
    await w.item("a", b"new\n", revision="v9")
    other = await w.item("b", b"old\n", revision="other-item")
    assert other.key == item.key  # 13: the same bytes under another item
    asked = ["was-failed", "was-denied", "was-skipped", "other-item", "never", "0" * 64, "V1"]
    answers = [
        await w.get(item.asset, **params)
        for one in asked
        for params in ({"revision": one}, {"revision": one, "range": "lines=1"})
    ]
    body = checked(answers[0])
    assert (body["status"], body["warnings"]) == ("revision_unavailable", [])
    for response in answers:
        assert raw(response) == raw(answers[0])
    for one in asked:
        assert one not in answers[0].text
    assert w.store.gets == []
    assert await w.text(item, revision="v1") == "old\n"
    assert await w.text(item, revision="v9") == await w.text(item) == "new\n"


async def test_a_visible_item_whose_current_revision_was_not_fetched(w: ItemWorld) -> None:
    """9: nothing vouches that it is still readable at the source."""
    item = await w.item("a", b"old\n", revision="v1")
    await w.item("a", revision="v2", status="denied")
    never = await w.get(NEVER)
    assert raw(await w.get(item.asset)) == raw(never)
    for revision in ("v1", "v2", "none"):
        body = await w.body(item, revision=revision)
        assert body["status"] == "revision_unavailable"
    assert w.store.gets == []


# ---- 10: the warnings ----------------------------------------------------------------------------


async def test_the_warnings(w: ItemWorld) -> None:
    item = await w.item("a", revision="v1")
    partial, unfinished = await w.new_source(complete=False), await w.new_source(complete=None)

    async def warned(one: Item, sources: str | None = None, **params: str) -> tuple[Any, Any]:
        body = checked(await w.get(one.asset, sources=sources, **params))
        results = body["results"]
        return body["warnings"], results[0]["warnings"] if results else None

    assert await warned(item) == ([], [])
    for source in (partial, unfinished):
        other = await w.item(f"in {source}", source=source)
        assert await warned(other) == (["scope_incomplete"], [])
        assert await warned(item) == ([], [])  # another source says nothing of this one
        assert await warned(other, range="lines=99") == (["scope_incomplete"], [])
        assert await warned(other, revision="none") == ([], None)
    narrowed = f"{w.source},{uuid4()}"
    assert await warned(item, narrowed) == (["scope_incomplete"], [])
    assert await warned(item, narrowed, revision="none") == (["scope_incomplete"], None)
    await w.item("a", revision="v2")
    assert await warned(item, revision="v1") == ([], ["stale"])
    assert await warned(item, revision="v2") == ([], [])
    await w.execute(
        "INSERT INTO coverage_items (asset_id, source_id, state, updated_at) "
        "VALUES (%s, %s, 'stale', now())",
        item.asset,
        w.source,
    )
    assert await warned(item) == ([], ["stale"])


# ---- 13: untrusted text, hashes and quiet --------------------------------------------------------


async def test_source_text_stays_in_its_fields_and_nothing_is_logged(
    w: ItemWorld, caplog: pytest.LogCaptureFixture
) -> None:
    book = fake("layout sheets", f"at sheet={CANARY}sheet!A1", f"sheet {CANARY}text")
    item = await w.item(
        "book",
        book,
        FAKE,
        revision=f"{CANARY}revision",
        title=f"{CANARY}title",
        path=f"docs/{CANARY}path",
        extract=True,
    )
    hidden = await w.item("hidden", revision=f"{CANARY}hidden", groups=(OTHERS,))
    place = {"range": f"sheet={CANARY}sheet!A1", "revision": item.revision}
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    given = await w.get(item.asset, **place)
    others = [
        await w.get(hidden.asset, revision=hidden.revision),
        await w.get(item.asset, revision=f"{CANARY}asked"),
        await w.get(item.asset, range=f"{CANARY}asked"),
    ]
    w.store.failure = RuntimeError(f"{CANARY}error {item.key}")
    others.append(await w.get(item.asset, **place))
    # The test's own HTTP client logs the address it asks for.
    records = [record for record in caplog.records if not record.name.startswith("httpx")]

    assert [response.status_code for response in others] == [404, 200, 400, 503]
    body = checked(given)
    (result,) = body["results"]
    assert result.pop("title") == f"{CANARY}title"
    assert result.pop("path") == f"docs/{CANARY}path"
    assert result.pop("content") == f"{CANARY}text"
    assert result["citation"].pop("anchor") == f"sheet={CANARY}sheet!A1"
    assert result["citation"].pop("revision") == f"{CANARY}revision"
    said = json.dumps(body)
    for response in others:
        said += response.text
    for response in (given, *others):
        said += str(response.headers.raw)
    logged = "".join(f"{r.getMessage()} {r.__dict__.get('fields', '')} {r.args}" for r in records)
    assert logged
    for text in (said, logged):
        assert CANARY not in text
        assert HASH.search(text) is None
        assert "fresh_until" not in text
    assert "team/readers" not in logged


async def test_a_hash_is_only_the_revision_of_a_citation(w: ItemWorld) -> None:
    """13: for an item whose revision is ``sha256:`` of its bytes, and for a ``git:`` one."""
    content = b"the same bytes\n"
    first = await w.item("a", content, revision="git:" + "a" * 40)
    named = await w.item("b", content, revision=f"sha256:{first.key}")
    for item, count in ((first, 0), (named, 1)):
        for params in ({}, {"revision": item.revision}, {"range": "lines=1"}, {"range": "page=1"}):
            response = await w.get(item.asset, **params)
            assert HASH.findall(response.text) == [first.key] * count
            for result in checked(response)["results"]:
                assert result["citation"]["revision"] == item.revision
    # Asked for by the other item's revision or by the hash itself, the shared blob is not given.
    w.store.gets.clear()
    for item, other in ((first, named.revision), (named, first.revision), (first, first.key)):
        body = await w.body(item, revision=other)
        assert body["status"] == "revision_unavailable"
    assert w.store.gets == []


MODULES = ("read_query_policy", "read_calc", "read_store", "read_route")
FORBIDDEN = re.compile(r"fresh_until|hash|digest|brain\.core\.catalog", re.IGNORECASE)


def names_in(source: str) -> set[str]:
    """Every identifier, import and string of a module but its docstrings."""
    tree = ast.parse(source)
    skipped = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    found: set[str] = set()
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        for name in ("id", "attr", "arg", "name", "asname", "module"):
            value = getattr(node, name, None)
            if isinstance(value, str):
                found.add(value)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


@pytest.mark.parametrize("name", MODULES)
def test_the_new_modules_name_no_hash_and_no_end_of_freshness(name: str) -> None:
    source = (Path(read_route.__file__).parent / f"{name}.py").read_text(encoding="utf-8")
    assert [one for one in names_in(source) if FORBIDDEN.search(one)] == []


def test_the_name_check_can_fail() -> None:
    bad = (
        "from brain.core.catalog import x\n\ndef f(a):\n    return a.content_hash, 'fresh_until'\n"
    )
    assert len([one for one in names_in(bad) if FORBIDDEN.search(one)]) == 3


def test_checked_refuses_a_body_with_another_key() -> None:
    response = httpx.Response(200, json={"format": 1})
    with pytest.raises(AssertionError):
        checked(response)
