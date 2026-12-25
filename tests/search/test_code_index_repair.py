"""The job notices shards that are incomplete or mixed and has the repository indexed again
(M08-14 criteria 1 to 3, 6 and 7). Real PostgreSQL, real Zoekt and indexer; synthetic data only."""

from __future__ import annotations

import asyncio
import random
import shutil
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

import pytest

from brain.search import zoekt_client
from brain.search.search_errors import CodeIndexRejected
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from tests.search import code_support as c
from tests.search.code_bulk import spool_archive
from tests.search.code_support import CodeWorld

pytestmark = pytest.mark.anyio

FILES = {b"a.txt": b"needle one\n", b"b.txt": b"needle two\n", b"c.txt": b"needle three\n"}
OLD = "0" * 64


async def counts(code: CodeWorld, source: UUID, repo: int) -> tuple[int, int]:
    """The files of the repository at its newest snapshot, and in all its shards."""
    name = c.repository_name(source, repo)
    snapshot = await code.newest(source, repo)
    assert snapshot is not None
    client = ZoektClient(code.settings())
    try:
        held = await client.shards([name])
        at = await client.documents_at({name: snapshot})
    finally:
        await client.aclose()
    return at.get(name, 0), held[name].documents if name in held else 0


async def settles(code: CodeWorld, source: UUID, repo: int, expected: tuple[int, int]) -> None:
    async with asyncio.timeout(c.WAIT_SECONDS):
        while code.requests(source) or await counts(code, source, repo) != expected:
            await asyncio.sleep(0.2)


async def put(
    code: CodeWorld, source: UUID, repo: int, snapshot: str, files: Mapping[bytes, bytes]
) -> None:
    """Give the indexer shards of ``files``, as ``snapshot``, that no job made."""
    name = c.repository_name(source, repo)
    await spool_archive(code, name, snapshot, {path.decode(): body for path, body in files.items()})


def shard_file(code: CodeWorld, source: UUID, repo: int) -> Path:
    index = Path(services.require(services.ZOEKT_INDEX_DIR))
    (first,) = index.glob(f"{c.repository_name(source, repo)}_v*.00000.zoekt")
    return first


def numbered(shard: Path, number: int) -> Path:
    return shard.with_name(shard.name.replace(".00000.", f".{number:05d}."))


def place(kept: Path, shard: Path) -> None:
    draft = shard.with_suffix(".tmp")
    shutil.copyfile(kept, draft)
    draft.rename(shard)


async def aside(
    code: CodeWorld, source: UUID, repo: int, snapshot: str, files: Mapping[bytes, bytes]
) -> Path:
    """A copy of a shard of ``files`` at ``snapshot``, to put beside others later."""
    await put(code, source, repo, snapshot, files)
    async with asyncio.timeout(c.WAIT_SECONDS):
        while code.requests(source) or (await code.served(source)).get(f"r{repo}") != frozenset(
            {snapshot}
        ):
            await asyncio.sleep(0.2)
    kept = code.tmp / f"{source}-{repo}.shard"
    shutil.copyfile(shard_file(code, source, repo), kept)
    return kept


def first_of(files: Mapping[bytes, bytes], count: int) -> dict[bytes, bytes]:
    return dict(list(files.items())[:count])


@pytest.mark.parametrize("mix", ["too few", "too few beside old", "old behind a gap"])
async def test_an_interrupted_replacement_is_repaired(zoekt: CodeWorld, mix: str) -> None:
    source = await zoekt.source()
    await zoekt.repository(source, 1, FILES)
    await zoekt.index(source)
    snapshot = await zoekt.newest(source, 1)
    assert snapshot is not None
    await settles(zoekt, source, 1, (3, 3))
    if mix == "too few":
        await put(zoekt, source, 1, snapshot, first_of(FILES, 1))
        await settles(zoekt, source, 1, (1, 1))
    else:
        kept = await aside(zoekt, source, 1, OLD, first_of(FILES, 1))
        held = 2 if mix == "too few beside old" else 3
        await put(zoekt, source, 1, snapshot, first_of(FILES, held))
        await settles(zoekt, source, 1, (held, held))
        place(kept, numbered(shard_file(zoekt, source, 1), 1 if held == 2 else 2))
        await settles(zoekt, source, 1, (held, held + 1))

    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == [f"r1.{snapshot}.tar"]
    await settles(zoekt, source, 1, (3, 3))
    found = await zoekt.find("needle", source)
    assert sorted(line.text for hit in found.hits for line in hit.lines) == [
        "needle one",
        "needle three",
        "needle two",
    ]
    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == []
    index = Path(services.require(services.ZOEKT_INDEX_DIR))
    assert len(list(index.glob(f"{c.repository_name(source, 1)}_v*"))) == 1
    assert not (index / ".staging").exists()


async def test_a_whole_repository_is_left_alone(zoekt: CodeWorld) -> None:
    """Every file counts as one document, whatever Zoekt makes of its content."""
    letters = random.Random(14)
    many = "".join(chr(letters.randrange(0x4E00, 0x9FFF)) for _ in range(40_000)).encode()
    files = {
        b"empty.txt": b"",
        b"binary.bin": b"\x00\x01\x02 needle",
        b"trigrams.txt": many,
        b"same-1.txt": b"needle\n",
        b"same-2.txt": b"needle\n",
        b'a\n"quoted" name.txt': b"needle quoted\n",
    }
    source = await zoekt.source()
    await zoekt.repository(source, 1, files)
    await zoekt.index(source)
    await settles(zoekt, source, 1, (len(files), len(files)))
    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == []


async def test_repositories_with_the_same_files_are_counted_apart(zoekt: CodeWorld) -> None:
    """Two repositories share the newest snapshot ``S``; a third one's old shard is named ``S``."""
    source = await zoekt.source()
    other = {b"x.txt": b"x\n", b"y.txt": b"y\n", b"z.txt": b"z\n"}
    for repo, files in ((1, FILES), (2, FILES), (3, other)):
        await zoekt.repository(source, repo, files, full=f"acme/repo-{repo}")
    await zoekt.index(source)
    same = await zoekt.newest(source, 1)
    newest = await zoekt.newest(source, 3)
    assert same is not None
    assert newest is not None
    assert same == await zoekt.newest(source, 2) != newest
    kept = await aside(zoekt, source, 3, same, first_of(other, 1))
    await put(zoekt, source, 3, newest, first_of(other, 2))
    await settles(zoekt, source, 3, (2, 2))
    place(kept, numbered(shard_file(zoekt, source, 3), 1))
    await settles(zoekt, source, 3, (2, 3))

    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == [f"r3.{newest}.tar"]


async def test_a_shard_nobody_knows_is_removed(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    await zoekt.repository(source, 1, FILES)
    await zoekt.index(source)
    snapshot = await zoekt.newest(source, 1)
    assert snapshot is not None
    await put(zoekt, source, 299, OLD, first_of(FILES, 1))
    await zoekt.until(source, {"r1": snapshot, "r299": OLD})
    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == ["r299.delete"]
    await zoekt.until(source, {"r1": snapshot})


async def test_the_list_bound_is_not_reached_however_many_repositories(
    zoekt: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await zoekt.source()
    for repo in range(1, 7):
        await zoekt.repository(source, repo, {b"a.txt": b"needle %d\n" % repo}, full=f"a/r{repo}")
    await zoekt.index(source)
    alone = await zoekt.find("needle", source)
    assert len(alone.hits) == 6
    # One list of all six passes this bound (about 1 KB each); a list of two does not.
    monkeypatch.setattr(zoekt_client, "MAX_RESPONSE_BYTES", 4000)
    monkeypatch.setattr(zoekt_client, "GROUP", 2)
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    found = await zoekt.find("needle", source)
    assert {hit.asset.id for hit in found.hits} == {hit.asset.id for hit in alone.hits}
    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == []
    monkeypatch.setattr(zoekt_client, "GROUP", 500)
    with pytest.raises(CodeIndexRejected):
        await zoekt.find("needle", source)
