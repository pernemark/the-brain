"""An installation that was written without versions is mended by each source's next index job, and
only what is wrong is embedded again (M12-75 criterion 4). Real PostgreSQL and OpenSearch, the fake
embedder, synthetic data."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.core import text_policy
from brain.permissions.index_terms_policy import FIELD_EVIDENCE
from brain.search import chunks_calc, index_compare, index_rebuild
from tests.search import late_support as late
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search import reindex_support as s
from tests.search.support import ALICE, Recording, World, lines

pytestmark = pytest.mark.anyio

RIGHT = 10  # items, each of
CHUNKS = 100
WRONG = ("title", "path", "text", "revision", "missing", "evidence")
GONE = "gone"  # deleted, its document is there without an entry


async def as_main_left_it(world: World) -> None:
    """The entries of the release before this one: not compared."""
    await world.execute("UPDATE search_index_entries SET compared = false")


async def write_over(world: World, asset: UUID, **fields: Any) -> None:
    """A late write of the old kind over the asset's documents."""
    documents = await world.documents()
    changed = {
        id_: {**document, **fields}
        for id_, document in documents.items()
        if document["asset_id"] == str(asset)
    }
    assert changed
    await q.put(world, await world.index(), changed)


async def broken(world: World, embedder: s.Texts) -> tuple[UUID, dict[str, UUID]]:
    """A source with 1,000 right documents and each kind of wrong ones; its items by name."""
    source = await world.source()
    assets = {
        f"right-{n}": await world.add(
            source, f"right-{n}", lines(*(f"right {n} {chunk}" for chunk in range(CHUNKS)))
        )
        for n in range(RIGHT)
    }
    for name in (*WRONG, GONE):
        assets[name] = await world.add(source, name, lines(f"wrong {name}"), title=f"T {name}")
    await world.run(source, embedder, late.AsMain())
    index = await world.index()
    await write_over(world, assets["title"], title="withdrawntitle")
    await write_over(world, assets["path"], path="older/path")
    await write_over(world, assets["text"], extraction_id=str(uuid4()), body="withdrawntext")
    await write_over(world, assets["revision"], revision_id=str(uuid4()), body="oldtext")
    await write_over(world, assets["evidence"], **{FIELD_EVIDENCE: str(uuid4())})
    await world.call("DELETE", f"/{index}/_doc/{assets['missing']}:0")
    kept = await world.documents()
    await world.delete(source, GONE)
    await world.run(source, embedder, late.AsMain())
    await q.put(world, index, {f"{assets[GONE]}:0": kept[f"{assets[GONE]}:0"]})
    await as_main_left_it(world)
    embedder.texts.clear()
    return source, assets


@pytest.fixture(autouse=True)
def one_chunk_for_each_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 15)


@pytest.mark.parametrize("evidence", [False, True], ids=["", "with new evidence"])
async def test_the_next_index_job_writes_only_what_is_wrong(
    world: World, caplog: pytest.LogCaptureFixture, evidence: bool
) -> None:
    """Mutations: every entry written again; the comparison without the extraction, the title, the
    count of the chunks or the evidence, or with the catalog's evidence; ``compared`` left false."""
    embedder = s.Texts(8)
    source, assets = await broken(world, embedder)
    if evidence:
        for name in assets:
            if name != GONE:
                await world.grant(assets[name], (ALICE,))
    before, items = await late.versions(world), RIGHT + len(WRONG)
    assert len(before) == RIGHT * CHUNKS + len(WRONG)
    assert max(before.values()) < 10, "small versions, as main gives them"
    assert await r.check(world, embedder) == index_rebuild.CheckReport(
        "pending", await world.index(), pending=items
    )
    assert len((await q.find(world, "withdrawntitle", source, embedder=None)).hits) == 1
    answered: list[int] = []

    async def meanwhile(request: httpx.Request) -> None:
        del request
        await world.refresh()
        answered.append(len((await q.find(world, "right", source, limit=50)).hits))

    caplog.set_level(logging.INFO)
    await world.run(source, embedder, r.Hooked(meanwhile))

    assert answered
    assert set(answered) == {RIGHT}
    assert sorted(embedder.texts) == sorted(f"wrong {name}" for name in WRONG)
    after = await late.versions(world)
    right = {id_ for name in assets if name.startswith("right") for id_ in _ids(assets[name])}
    assert {id_: after[id_] - before[id_] for id_ in right} == dict.fromkeys(right, int(evidence))
    assert set(after) == right | {f"{assets[name]}:0" for name in WRONG}
    mended = await world.documents()
    for name in WRONG:
        document = mended[f"{assets[name]}:0"]
        ((revision, current),) = await world.rows(
            "SELECT current_revision_id, current_evidence_id FROM assets WHERE id = %s",
            assets[name],
        )
        assert (document["title"], document["body"]) == (f"T {name}", f"wrong {name}")
        assert document["path"] == name
        assert (document["revision_id"], document[FIELD_EVIDENCE]) == (str(revision), str(current))
        assert document["extraction_id"] == str((await late.link_of(world, assets[name]))[1])
        assert len(document["vector"]) == 8
    for word in ("withdrawntitle", "withdrawntext", "oldtext", GONE):
        assert (await q.find(world, word, source)).hits == ()
    assert (await r.check(world, embedder)).state == "ok"
    (event,) = [record for record in caplog.records if record.getMessage() == "index_compared"]
    assert event.fields == {  # type: ignore[attr-defined]
        "source_id": str(source),
        "compared": items,
        "rewritten": len(WRONG),
    }


def _ids(asset: UUID) -> set[str]:
    return {f"{asset}:{chunk}" for chunk in range(CHUNKS)}


async def test_a_second_job_compares_nothing(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    embedder = s.Texts(8)
    source, _ = await broken(world, embedder)
    await world.run(source, embedder)
    embedder.texts.clear()
    caplog.clear()
    caplog.set_level(logging.INFO)
    second = Recording()
    await world.run(source, embedder, second)
    assert [request for request in second.requests if request.endswith("/_search")] == []
    assert "POST /_bulk" not in second.requests
    assert embedder.texts == []
    assert "index_compared" not in [record.getMessage() for record in caplog.records]


async def test_a_wrong_chunk_of_many_and_one_that_is_missing(world: World) -> None:
    """Both past the first page of an answer; and a chunk past the count of an item, which is not
    the comparison's, whether the item is right or misses another chunk. Mutations: the comparison
    without the count, and without the range of the chunks."""
    source = await world.source()
    texts = [f"line number {n}" for n in range(3)]
    whole = await world.add(source, "whole", lines(*texts))
    short = await world.add(source, "short", lines(*texts))
    other = await world.add(source, "other", lines(*texts))
    longer = await world.add(source, "longer", lines(*texts))
    gap = await world.add(source, "gap", lines(*texts))
    embedder = s.Texts(8)
    await world.run(source, embedder, late.AsMain())
    index = await world.index()
    documents = await world.documents()
    await world.call("DELETE", f"/{index}/_doc/{short}:2")
    await world.call("DELETE", f"/{index}/_doc/{gap}:1")
    past = {f"{asset}:3": {**documents[f"{asset}:2"], "chunk": 3} for asset in (longer, gap)}
    await q.put(world, index, past)
    last = f"{other}:2"
    await q.put(world, index, {last: {**documents[last], "extraction_id": str(uuid4())}})
    await as_main_left_it(world)
    embedder.texts.clear()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(index_compare, "PAGE", 2)
        patched.setattr(index_compare, "DOCUMENTS", 2)
        await world.run(source, embedder)
    assert sorted(embedder.texts) == sorted(texts * 3)
    assert await world.documents() == documents
    found = await late.versions(world)
    assert {found[f"{asset}:{n}"] for asset in (whole, longer) for n in range(3)} == {1}


async def test_a_wrong_document_that_is_not_searchable_yet(world: World) -> None:
    """A late write of a moment ago: the comparison may not read the state before it. Mutation: no
    refresh before the comparison (an index refreshes itself too, but not while the test forbids
    it)."""
    source = await world.source()
    asset = await world.add(source, "a", lines("text"))
    await world.run(source, None, late.AsMain())
    index = await world.index()
    await world.call("PUT", f"/{index}/_settings", {"index": {"refresh_interval": "-1"}})
    ((id_, document),) = (await world.documents()).items()
    await world.call("PUT", f"/{index}/_doc/{id_}", {**document, "title": "withdrawntitle"})
    await as_main_left_it(world)
    await world.run(source)
    assert [document["title"] for document in await world.of(asset)] == ["a"]


async def test_the_longest_paths_stop_no_comparison(world: World) -> None:
    """An answer about them stays within its bound, so that the other items of the source are
    mended. Mutation: 500 documents, or 100, in one answer."""
    source = await world.source()
    text = lines(*(f"line number {n}" for n in range(100)))
    long = await world.add(source, "long", text, path="\x01" * text_policy.MAX_PATH_BYTES)
    other = await world.add(source, "other", lines("text"))
    embedder = s.Texts(8)
    await world.run(source, embedder, late.AsMain())
    await write_over(world, other, title="withdrawntitle")
    await as_main_left_it(world)
    embedder.texts.clear()
    await world.run(source, embedder)
    assert embedder.texts == ["text"]
    assert [document["title"] for document in await world.of(other)] == ["other"]
    assert len(await world.of(long)) == 100
    assert (await r.check(world, embedder)).state == "ok"


async def test_the_forms_of_a_right_entry(world: World) -> None:
    """No title, no evidence, no extraction, a failed one: compared, and nothing written."""
    source = await world.source()
    await world.add(source, "no-title", lines("a"))
    await world.add(source, "no-evidence", lines("b"), title="B", principals=None)
    await world.add(source, "no-extractor", link="no_extractor")
    await world.add(source, "no-link", link=None)
    await world.add(source, "broken-file", link="failed")
    await world.run(source, None, late.AsMain())
    await as_main_left_it(world)
    before = await late.versions(world)
    assert (await r.check(world)).pending == 5
    transport = Recording()
    await world.run(source, None, transport)
    assert "POST /_bulk" not in transport.requests
    assert await late.versions(world) == before
    assert (await r.check(world)).state == "ok"


async def test_an_entry_that_is_written_again_anyway_is_not_compared(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("a"), title="before")
    await world.run(source, None, late.AsMain())
    await as_main_left_it(world)
    await late.set_title(world, asset, "after")
    caplog.set_level(logging.INFO)
    transport = Recording()
    await world.run(source, None, transport)
    assert not [request for request in transport.requests if request.endswith("/_search")]
    assert "index_compared" not in [record.getMessage() for record in caplog.records]
    assert [document["title"] for document in await world.of(asset)] == ["after"]
    assert (await r.check(world)).state == "ok"


async def test_a_job_that_ends_in_the_middle_goes_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_compare, "PAGE", 2)
    source = await world.source()
    assets = [await world.add(source, f"a-{n}", lines(f"text {n}")) for n in range(6)]
    embedder = s.Texts(8)
    await world.run(source, embedder, late.AsMain())
    first, last = min(assets), max(assets)
    for asset in (first, last):
        await write_over(world, asset, title="withdrawntitle")
    await as_main_left_it(world)
    embedder.texts.clear()
    searches = 0

    async def stops(request: httpx.Request) -> httpx.Response | None:
        nonlocal searches
        searches += request.url.path.endswith("/_search")
        return httpx.Response(503) if searches > 3 else None

    with pytest.raises(Exception, match="could not be reached"):
        await world.run(source, embedder, r.Hooked(stops))
    left = await world.rows("SELECT asset_id FROM search_index_entries WHERE NOT compared")
    assert len(left) == 5  # one of the first page was wrong
    assert await s.marked(world, source) == 1
    assert embedder.texts == []

    seen: list[Any] = []

    async def asked(request: httpx.Request) -> None:
        if request.url.path.endswith("/_search"):
            seen.append(json.loads(request.content)["query"]["bool"]["filter"])

    await world.run(source, embedder, r.Hooked(asked))
    compared = {asset for clause in seen for asset in _asked(clause)}
    assert len(compared) == 4
    assert str(first) not in compared
    assert sorted(embedder.texts) == sorted(f"text {assets.index(a)}" for a in (first, last))
    assert (await q.find(world, "withdrawntitle", source)).hits == ()
    assert (await r.check(world, embedder)).state == "ok"


def _asked(clause: Sequence[Any]) -> list[str]:
    return [asset for part in clause for asset in part.get("terms", {}).get("asset_id", [])]


async def test_a_disabled_source_is_compared_once_it_is_enabled(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("text"))
    await world.run(source, None, late.AsMain())
    await write_over(world, asset, title="withdrawntitle")
    await as_main_left_it(world)
    await world.execute("UPDATE sources SET enabled = false")
    transport = Recording()
    await world.run(source, None, transport)
    assert transport.requests == []
    assert (await r.check(world)).state == "ok"  # no search returns them
    await world.execute("UPDATE sources SET enabled = true")
    assert (await r.check(world)).pending == 1
    await world.run(source)
    assert [document["title"] for document in await world.of(asset)] == ["a"]
    assert (await r.check(world)).state == "ok"
