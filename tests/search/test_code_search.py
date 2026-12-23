"""Code search (M08-5 criteria 4, 5, 7 and 8): the mapping with a scripted Zoekt, and the whole way
through the real indexer and server. Real PostgreSQL and Git mirrors; synthetic data only."""

from __future__ import annotations

import json
from dataclasses import fields, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.connectors.github import git_path_policy as github
from brain.core.catalog import evidence
from brain.extraction.anchors import LineAnchor
from brain.permissions.hit_verification import Hit, verify_hits
from brain.permissions.index_terms_policy import query_filter
from brain.search import code_manifest as manifest
from brain.search import code_search
from brain.search.code_items_policy import snapshot_id
from brain.search.code_results import CodeHit, CodeLines, CodeResults
from brain.search.code_search import MAX_LIMIT
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_bulk import spool_archive
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

EMPTY = CodeResults((), False, None)


def ids(results: CodeResults) -> list[UUID]:
    return [hit.asset.id for hit in results.hits]


def paths(results: CodeResults) -> set[str]:
    return {hit.asset.path.removeprefix("acme/widgets/") for hit in results.hits}


async def indexed(code: CodeWorld, source: UUID) -> str:
    """Run the job against a silent Zoekt; the snapshot of repository 1."""
    await code.run(source, c.scripted())
    found = await code.newest(source, 1)
    assert found is not None
    return found


class Verified:
    """Records what reaches ``verify_hits``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hits: list[Hit[Any]] = []

        async def spy(conn: Any, subject: Any, scope: Any, hits: Any, **values: Any) -> Any:
            self.hits.extend(hits)
            return await verify_hits(conn, subject, scope, hits, **values)

        monkeypatch.setattr(code_search, "verify_hits", spy)

    @property
    def assets(self) -> list[UUID]:
        return [hit.asset_id for hit in self.hits]


# --- the whole way -------------------------------------------------------------------------------


async def test_end_to_end(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    content = b"one\ntwo\n  synthetic_needle(3)\nfour\nsynthetic_needle\n"
    made = await zoekt.repository(source, 1, {b"src/a b.py": content, b"other.py": b"nothing\n"})
    await zoekt.index(source)
    found = await zoekt.find("synthetic_needle", source)
    (hit,) = found.hits
    ((revision, url),) = await zoekt.rows(
        "SELECT current_revision_id, canonical_url FROM assets WHERE id = %s", made[b"src/a b.py"]
    )
    assert (hit.asset.id, hit.revision_id) == (made[b"src/a b.py"], revision)
    assert hit.asset.canonical_url == url
    assert url == f"https://git.example.test/acme/widgets/blob/{c.COMMIT}/src/a%20b.py"
    assert hit.asset.path == "acme/widgets/src/a%20b.py"
    assert [(line.start, line.end, line.text) for line in hit.lines] == [
        (3, 3, "  synthetic_needle(3)"),
        (5, 5, "synthetic_needle"),
    ]
    assert hit.lines[0].anchor == LineAnchor(3, 3)
    assert not found.more
    assert found.fresh_until is not None
    await zoekt.run(source)
    assert zoekt.requests(source) == []


async def test_a_path_match_and_an_unindexed_file(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    files = {
        b"docs/needle_name.md": b"text\n",
        b"data.bin": b"needle_name\x00\n",
        b"PK\x03\x04needle_name": b"not a zip archive\n",
        b"\n\"'\\ ?.txt": b"needle_name\n",
        "å/日本語.txt".encode(): b"x\nneedle_name\n",
    }
    made = await zoekt.repository(source, 1, files)
    await zoekt.index(source)
    found = await zoekt.find("needle_name", source)
    by_id = {hit.asset.id: [line.start for line in hit.lines] for hit in found.hits}
    assert by_id == {
        made[b"docs/needle_name.md"]: [],
        made[b"PK\x03\x04needle_name"]: [],
        made[b"\n\"'\\ ?.txt"]: [1],
        made["å/日本語.txt".encode()]: [2],
    }
    unindexed = await zoekt.find("NOT-INDEXED", source)
    assert (unindexed.hits, unindexed.more) == ((), False)


async def test_a_changed_file_is_found_at_its_new_revision_only(
    zoekt: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await zoekt.source()
    old = {b"a.txt": b"needle old\n", b"b.txt": b"needle kept\n"}
    made = await zoekt.repository(source, 1, old)
    await zoekt.index(source)
    await zoekt.mirror(source, 1, {b"a.txt": b"needle new\n"})
    await zoekt.add(source, 1, b"a.txt", b"needle new\n", kind="changed")
    seen = Verified(monkeypatch)
    # The shard is that of the old snapshot: its file maps to a revision that is not current.
    assert ids(await zoekt.find("needle", source)) == [made[b"b.txt"]]
    assert set(seen.assets) == set(made.values())
    await zoekt.index(source)
    found = await zoekt.find("needle", source)
    assert {hit.lines[0].text for hit in found.hits} == {"needle new", "needle kept"}


async def test_a_shard_older_than_the_catalog_is_replaced_by_the_next_run(
    zoekt: CodeWorld,
) -> None:
    """Of two archives spooled in one second the indexer may take the older one (PR #271)."""
    source = await zoekt.source()
    made = await zoekt.repository(source, 1, {b"a.txt": b"needle\n"})
    await zoekt.index(source)
    snapshot = await zoekt.newest(source, 1)
    assert snapshot is not None
    name = c.repository_name(source, 1)
    older = "f" * 64
    await spool_archive(zoekt, name, older, {"a.txt": b"needle stale\n"})
    await zoekt.until(source, {"r1": older})
    assert await zoekt.find("needle", source) == EMPTY  # no manifest has that snapshot
    await zoekt.index(source)
    assert await zoekt.served(source) == {"r1": {snapshot}}
    assert ids(await zoekt.find("needle", source)) == [made[b"a.txt"]]


async def test_a_removed_repository_leaves_zoekt(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    await zoekt.repository(source, 1, {b"a.txt": b"needle\n"})
    await zoekt.index(source)
    await zoekt.delete(source, 1, b"a.txt")
    await zoekt.index(source)
    assert await zoekt.served(source) == {}


PROBES = {
    "a.b": b"axb\n",
    "foo.*bar": b"foo and bar\n",
    "x|y": b"x\ny\n",
    "(?i)secret": b"SECRET secret\n",
    "[a-z]": b"abc\n",
    "^x$": b"x\n",
    "a{2}": b"aa\n",
    "(?s).*": b"anything\n",
    "r:.*": b"r:abc\n",
    '" or r:': b"or r\n",
    "-r:x": b"r:x\n",
    "case:yes": b"case\n",
    "or": b"o r\n",
    ".": b"no full stop\n",
    "(": b"no bracket\n",
    "\\": b"no backslash\n",
    "z" * 512: b"z" * 511 + b"\n",
}


async def test_probes_match_only_literally(zoekt: CodeWorld) -> None:
    """Each probe finds the file that holds it, never the one its syntax would match, and never a
    file of a source outside the scope."""
    source, outside = await zoekt.source(), await zoekt.source()
    files: dict[bytes, bytes] = {}
    for number, (text, near) in enumerate(PROBES.items()):
        # Zoekt does not index a file of fewer than three bytes.
        files[b"%d/holds" % number] = b"<" + text.encode() + b">\n"
        files[b"%d/near" % number] = near
    made = await zoekt.repository(source, 1, files)
    await zoekt.repository(outside, 1, files)
    await zoekt.index(source)
    await zoekt.index(outside)
    for text in PROBES:
        found = set(ids(await zoekt.find(text, source)))
        lowered = text.lower().encode()
        folded = text == text.lower()  # `case:auto`: a text without upper case matches any case
        expected = {
            made[path]
            for path, content in files.items()
            if (lowered in content.lower() if folded else text.encode() in content)
            or (lowered in path)
        }
        assert found == expected, text
    assert await zoekt.find("(?i)SECRET", source) == EMPTY
    assert ids(await zoekt.find("SECRET", source)) == [made[b"3/near"]]


# --- mapping, with a scripted Zoekt --------------------------------------------------------------


async def test_a_hit_that_cannot_be_mapped_is_dropped_before_verification(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, outside = await code.source(), await code.source()
    made = await code.repository(source, 1, {b"a.txt": b"needle\n"})
    await code.repository(outside, 1, {b"other.txt": b"needle\n"})
    snapshot, foreign = await indexed(code, source), await indexed(code, outside)
    name, other = c.repository_name(source, 1), c.repository_name(outside, 1)
    found = [
        c.file_match(other, foreign, "other.txt"),  # not in the scope
        c.file_match(name, "0" * 64, "a.txt"),  # no manifest of that snapshot
        c.file_match(name, foreign, "other.txt"),  # another repository's snapshot
        c.file_match(name, snapshot, "b.txt"),  # not in the manifest
        c.file_match(name, snapshot, "A.TXT"),
        c.file_match(name, snapshot, "a.txt\ud800"),
        c.file_match(name, snapshot + "\n", "a.txt"),
        c.file_match(name, "HEAD", "a.txt"),
        c.file_match(name + "2", snapshot, "a.txt"),
        c.file_match(name + "\n", snapshot, "a.txt"),
        c.file_match("a.txt", snapshot, "a.txt"),
    ]
    seen = Verified(monkeypatch)
    served = {name: snapshot, other: foreign, name + "2": snapshot, name + "\n": snapshot}
    whole = c.scripted(c.answer(*found), served)
    assert await code.find("needle", source, transport=whole) == EMPTY
    assert seen.assets == [made[b"a.txt"]]  # for the selection, and no candidate
    seen.hits.clear()
    found.append(c.file_match(name, snapshot, "a.txt"))
    results = await code.find("needle", source, transport=c.scripted(c.answer(*found), served))
    assert ids(results) == [made[b"a.txt"]]
    assert seen.assets == [made[b"a.txt"]] * 2


async def test_identical_files_in_two_sources_map_to_their_own_assets(code: CodeWorld) -> None:
    files = {b"a.txt": b"needle\n"}
    made: dict[UUID, tuple[UUID, str]] = {}
    found: list[Any] = []
    for _ in range(2):
        source = await code.source()
        for repo in (1, 2):
            asset = (await code.repository(source, repo, files))[b"a.txt"]
            made[asset] = (source, c.repository_name(source, repo))
        await code.run(source, c.scripted())
        for repo in (1, 2):
            snapshot = await code.newest(source, repo)
            assert snapshot is not None
            text = c.chunk(f"needle {c.repository_name(source, repo)}\n".encode())
            found.append(c.file_match(c.repository_name(source, repo), snapshot, "a.txt", text))
    assert len({match["Version"] for match in found}) == 1
    everywhere = [source for source, _ in made.values()]
    results = await code.find("needle", *everywhere, transport=c.scripted(c.answer(*found)))
    assert {hit.asset.id: (hit.asset.source_id, hit.lines[0].text) for hit in results.hits} == {
        asset: (source, f"needle {name}") for asset, (source, name) in made.items()
    }


async def test_a_file_offered_twice_is_one_result(code: CodeWorld) -> None:
    source = await code.source()
    made = await code.repository(source, 1, {b"a.txt": b"needle\n", b"b.txt": b"needle\n"})
    snapshot, name = await indexed(code, source), c.repository_name(source, 1)
    found = [c.file_match(name, snapshot, path) for path in ("a.txt", "a.txt", "b.txt")]
    results = await code.find("needle", source, limit=2, transport=c.scripted(c.answer(*found)))
    assert ids(results) == [made[b"a.txt"], made[b"b.txt"]]
    assert not results.more


# --- the request ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [*PROBES, "x) (r:^brain", '\\" r:.* "'])
async def test_a_text_never_changes_the_restriction(code: CodeWorld, text: str) -> None:
    source = await code.source()
    await code.repository(source, 1, {b"a.txt": b"needle\n"})
    name = c.repository_name(source, 1)
    tapped = c.scripted(listed={name: await indexed(code, source)})
    await code.find(text, source, transport=tapped)
    (sent,) = tapped.of("/api/search")
    query = sent.request["Q"]
    head, tail = "type:filename ", f" case:auto (r:^({name})$)"
    assert query.startswith(head)
    assert query.endswith(tail)
    atom = query.removeprefix(head).removesuffix(tail)
    # The atom is one quoted string: no quote inside it is unescaped.
    assert atom[0] == atom[-1] == '"'
    inside = atom[1:-1]
    unquoted, position = "", 0
    while position < len(inside):
        assert inside[position] != '"'
        position += inside[position] == "\\"
        unquoted += inside[position]
        position += 1
    assert "".join(part[1:] if part[:1] == "\\" else part for part in _pieces(unquoted)) == text


def _pieces(pattern: str) -> list[str]:
    """The characters of a pattern, each with the backslash before it."""
    found, position = [], 0
    while position < len(pattern):
        size = 2 if pattern[position] == "\\" else 1
        found.append(pattern[position : position + size])
        position += size
    return found


async def test_invalid_text_sends_no_request(code: CodeWorld) -> None:
    source = await code.source()
    tapped = c.scripted()
    for text in ("", "a\nb", "\x00", "a\ud800b", "x" * 513, None, b"needle"):
        assert await code.find(text, source, transport=tapped) == EMPTY
    assert await code.find("needle", transport=tapped) == EMPTY  # no source: no filter
    assert await code.find("needle", source, transport=tapped, zoekt_url=None) == EMPTY
    assert tapped.exchanges == []


@pytest.mark.parametrize("limit", [0, -1, MAX_LIMIT + 1, True, "5", None, 1.0])
async def test_a_bad_limit_is_refused_first(code: CodeWorld, limit: object) -> None:
    with pytest.raises(ValueError, match="limit must be"):
        await code.find("", limit=limit)


async def test_the_restriction_is_that_of_the_query_filter(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not that of the scope as it came in, and it also decides which repositories are asked."""
    source, other = await code.source(), await code.source()
    await code.repository(source, 1, {b"a.txt": b"needle\n"})
    snapshot = await indexed(code, source)
    whole = query_filter

    def narrowed(*args: Any) -> Any:
        found = whole(*args)
        assert found is not None
        return replace(found, sources=(str(other),))

    monkeypatch.setattr(code_search, "query_filter", narrowed)
    match = c.file_match(c.repository_name(source, 1), snapshot, "a.txt")
    tapped = c.scripted(c.answer(match))
    assert await code.find("needle", source, other, transport=tapped) == EMPTY
    (sent,) = tapped.exchanges  # the list, and no search
    assert (sent.path, sent.request["Q"]) == ("/api/list", f"r:^brain-({other})-r[0-9]+$")


# --- limits --------------------------------------------------------------------------------------


async def scripted_files(code: CodeWorld, *granted: str) -> tuple[UUID, list[UUID]]:
    """A source with one matching file per entry, in order, each granted to that principal. The
    rows are written at once, as there may be many, and so is the manifest."""
    source = await code.source()
    revision = github.revision(c.blob_sha(b"needle\n"))
    ref = await code.store.put(b"needle\n", "text/plain")
    rows = await code.rows(
        "WITH a AS (INSERT INTO assets (source_id, external_id, path) "
        "SELECT %s, 'repo/1/file/' || lpad((n - 1)::text, 4, '0'), 'acme/widgets/' || n "
        "FROM generate_series(1, %s) n RETURNING id, external_id), "
        "r AS (INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
        "SELECT id, %s, %s, 'fetched' FROM a RETURNING id, asset_id) "
        "SELECT a.id, r.id FROM a JOIN r ON r.asset_id = a.id ORDER BY a.external_id",
        source,
        len(granted),
        revision,
        ref.content_hash,
    )
    async with code.connect() as conn:
        await conn.execute(
            "UPDATE assets SET current_revision_id = r.id FROM asset_revisions r "
            "WHERE r.asset_id = assets.id"
        )
        for (asset, _), principal in zip(rows, granted, strict=True):
            await evidence.record(conn, asset, "known", (principal,), datetime.now(UTC))
        files = await manifest.live_files(conn, source, "r1")
        await manifest.write(conn, source, "r1", snapshot_id(files), files)
    return source, [UUID(str(asset)) for asset, _ in rows]


async def offer(code: CodeWorld, source: UUID, count: int) -> q.Tapped:
    snapshot, name = await code.newest(source, 1), c.repository_name(source, 1)
    assert snapshot is not None
    return c.scripted(c.answer(*(c.file_match(name, snapshot, f"{n:04d}") for n in range(count))))


async def test_limit_and_more_count_verified_hits(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(code_search, "PIECE", 2)
    alice, bob = ALICE, BOB
    source, made = await scripted_files(code, bob, alice, bob, bob, bob, alice, bob, alice, bob)
    seen = [made[1], made[5], made[7]]
    tapped = await offer(code, source, 9)
    for limit, more in ((1, True), (2, True), (3, False), (50, False)):
        found = await code.find("needle", source, limit=limit, transport=tapped)
        assert (ids(found), found.more) == (seen[:limit], more)
        assert found.fresh_until is not None


async def test_a_file_behind_600_invisible_ones_is_found(code: CodeWorld) -> None:
    """Zoekt is asked for that file only (criterion 14 has this on real Zoekt)."""
    source, made = await scripted_files(code, *[BOB] * 600, ALICE)
    snapshot, name = await code.newest(source, 1), c.repository_name(source, 1)
    assert snapshot is not None

    def answered(request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)["Q"]
        files = [f"{n:04d}" for n in range(601) if f"{n:04d}" in asked]
        return httpx.Response(
            200, json=c.answer(*(c.file_match(name, snapshot, path) for path in files[:500]))
        )

    found = await code.find("needle", source, transport=c.searching({name: snapshot}, answered))
    assert ids(found) == [made[-1]]
    assert not found.more


def test_the_results_hold_no_score_count_or_offset() -> None:
    assert [field.name for field in fields(CodeResults)] == ["hits", "more", "fresh_until"]
    assert [field.name for field in fields(CodeHit)] == ["asset", "revision_id", "lines"]
    assert [field.name for field in fields(CodeLines)] == ["start", "end", "text"]
