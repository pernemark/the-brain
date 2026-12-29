"""``GET /read`` with ``form=extracted`` (M10-20 criteria 3 to 5): every status, the pieces, a
result read from its parts, and the permission before the form. Real PostgreSQL and S3, the real
extractors. Synthetic data only."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.api import read_route
from brain.core.s3_content_store import S3ContentStore
from brain.extraction.markdown_extractor import MarkdownExtractor
from tests.api.item_support import FAKE, OTHERS, READERS, Item, ItemWorld, checked, item_world
from tests.api.parts_support import PARTS_OVER, forget, parts, recorded, result_hash
from tests.api.run_support import raw
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio

FORM = {"form": "extracted"}
MARKED = (
    b"# Pears\n\n\n*Keep* them\ncool.\n\n```\nprune()\n```\n\n- one\n- two\n\n\n\n"
    b"## Plums\n\nRipe.\n"
)
WHOLE = "Pears\n\n*Keep* them\ncool.\n\n```\nprune()\n```\n\n- one\n- two\n\nPlums\n\nRipe."
PAGE = b"<html><body>\n<h1>Pears &amp; plums</h1>\n<p>Keep\ncool.</p>\n</body></html>\n"


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


async def said(w: ItemWorld, item: Item, **params: str) -> tuple[str, str | None, str | None]:
    """``(status, anchor, content)``."""
    body = await w.body(item, **params)
    (result,) = body["results"]
    return body["status"], result["citation"]["anchor"], result["content"]


async def test_lines_give_every_element_that_overlaps_them_whole(w: ItemWorld) -> None:
    """The anchor is the range around the elements, so it can be wider than the one asked for."""
    note = await w.item("note", MARKED, "text/markdown", extract=True)
    assert await said(w, note, range="lines=4", **FORM) == ("ok", "lines=4-5", "*Keep* them\ncool.")
    assert await said(w, note, range="lines=4") == ("ok", "lines=4", "*Keep* them\n")
    assert await said(w, note, range="lines=8", **FORM) == ("ok", "lines=7-9", "```\nprune()\n```")
    assert await said(w, note, range="lines=99", **FORM) == ("no_such_range", None, None)
    assert await said(w, note, range="page=1", **FORM) == ("no_such_range", None, None)
    page = await w.item("page", PAGE, "text/html", extract=True)
    assert await said(w, page, range="lines=2", **FORM) == ("ok", "lines=2", "Pears & plums")
    assert await said(w, page, **FORM) == ("ok", None, "Pears & plums\n\nKeep cool.")


async def test_the_whole_of_a_text_item_is_its_extracted_text_in_pieces(w: ItemWorld) -> None:
    note = await w.item("note", MARKED, "text/markdown", extract=True)
    assert await said(w, note) == ("ok", None, MARKED.decode())
    assert await said(w, note, **FORM) == ("ok", None, WHOLE)
    for limit in (1, 7, 100):
        assert "".join(await w.pieces(note, limit, **FORM)) == WHOLE
    code = await w.item("code", b"a = 1\n\n\nb = 2\n", "text/x-python", extract=True)
    status, anchor, content = await said(w, code, **FORM)
    assert (status, anchor) == ("ok", None)
    assert content is not None
    assert "a = 1" in content
    assert "b = 2" in content


async def test_every_status_of_the_extraction_and_never_the_source(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = await w.item("note", MARKED, "text/markdown")
    bytes_ = await w.item("bytes", b"a\nb\n", "application/octet-stream")
    broken = await w.item("broken", b"not the format", FAKE)
    nul = await w.item("nul", b"\x00\xff\xfe\x00\x01", "text/plain")
    every: list[dict[str, str]] = [{}, {"range": "lines=1"}]
    for place in every:
        assert await said(w, note, **place, **FORM) == ("not_ready", None, None)
    await w.extract()
    # A file that is searched as code only, with no extractor: the source is not given for it.
    assert await said(w, bytes_, range="lines=1") == ("ok", "lines=1", "a\n")
    for place in every:
        for item in (bytes_, broken, nul):
            assert await said(w, item, **place, **FORM) == ("unreadable", None, None)
    with monkeypatch.context() as patch:
        patch.setattr(read_route, "MAX_RESULT_BYTES", 1)
        for place in every:
            assert await said(w, note, **place, **FORM) == ("too_large", None, None)
        assert (await said(w, note))[0] == "ok"
    with monkeypatch.context() as patch:
        patch.setattr(read_route, "MAX_SOURCE_BYTES", 1)  # a bound of the source alone
        assert (await said(w, note))[0] == "too_large"
        assert await said(w, note, **FORM) == ("ok", None, WHOLE)
    await w.execute("DELETE FROM revision_extractions WHERE revision_id = %s", note.revision_id)
    for place in every:
        assert await said(w, note, **place, **FORM) == ("not_ready", None, None)


async def test_a_large_result_is_read_from_its_parts_at_lines_too(w: ItemWorld) -> None:
    lines = [f"Entry {n}: " + " ".join(f"w{n}x{i}" for i in range(60)) for n in range(2_500)]
    content = "\n\n".join(lines).encode()
    item = await w.item("long", content, "text/markdown")
    await w.extract(None, MarkdownExtractor())
    size = await w.extraction.rows(
        "SELECT size FROM content_objects WHERE content_hash = %s", await result_hash(w, item)
    )
    assert size[0][0] > PARTS_OVER
    assert len((await parts(w, item))["text"]) > 1
    w.factory.inner, sent = recorded(w.extraction.connect.url)

    assert "".join(await w.pieces(item, 100_000, **FORM)) == "\n\n".join(lines)
    assert await said(w, item, range="lines=4000-4001", **FORM) == ("ok", "lines=4001", lines[2000])
    assert "extraction_parts" in sent.tables()

    await forget(w, item)
    assert await said(w, item, range="lines=1", **FORM) == ("ok", "lines=1", lines[0])


async def test_the_permission_is_decided_before_the_form(w: ItemWorld) -> None:
    """5: an item that may not be seen, an older revision that may not be read (M10-17) and a
    revision that never was give the same bytes with ``form`` as without it, and the store is not
    asked."""
    old = await w.item("a", b"# old\n", "text/markdown", revision="v1", extract=True)
    await w.item(
        "a", b"# new\n", "text/markdown", revision="v2", groups=(READERS, OTHERS), extract=True
    )
    hidden = await w.item("hidden", b"secret\n", extract=True)
    w.store.gets.clear()
    asked: list[dict[str, str]] = [{}, {"range": "lines=1"}, {"start": "1", "limit": "2"}]
    for params in asked:
        refused = await w.get(old.asset, "eve", revision="v1", **params)
        assert checked(refused)["status"] == "revision_unavailable"
        for more in (params | FORM, {**params, "revision": "v0", **FORM}):
            assert raw(await w.get(old.asset, "eve", **{"revision": "v1", **more})) == raw(refused)
        if "start" not in params:
            gone: Any = await w.get(hidden.asset, "eve", **params)
            assert gone.status_code == 404
            assert raw(await w.get(hidden.asset, "eve", **params, **FORM)) == raw(gone)
    assert w.store.gets == []
    assert await w.text(old, revision="v1", **FORM) == "old"
    assert (await said(w, old, **FORM))[2] == "new"


async def test_a_result_that_is_damaged_is_not_ready(w: ItemWorld, s3_env: S3Env) -> None:
    note = await w.item("note", MARKED, "text/markdown", extract=True)
    s3_env.backdoor.overwrite(await result_hash(w, note), b"damaged")
    assert await said(w, note, **FORM) == ("not_ready", None, None)
    assert (await said(w, note))[0] == "ok"
