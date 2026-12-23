"""Zoekt spends no time on files the caller may not see (M08-5 criterion 15, third amendment of
2026-12-23). Real Zoekt and indexer; synthetic data only.

Zoekt reads the content of a file before it applies some filters on its path, and it ends a search
after 10 s with what it has. When a request reached hidden files with many matches, visible files
went missing from the answer. ``ContentBytesLoaded`` says what Zoekt read.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from brain.search import zoekt_client
from brain.search.code_results import CodeResults
from brain.search.search_errors import CodeIndexUnavailable
from brain.testing import services
from tests.search import query_support as q
from tests.search.code_bulk import delete, respool, shard
from tests.search.code_support import CodeWorld

pytestmark = pytest.mark.anyio

EMPTY = CodeResults((), False, None)
MIB = 1024 * 1024
FILLS = {"matching": b"0,0,", "not matching": b"0;0;"}
VISIBLE = b"one, two and 0,0\n"


def heavy(fill: bytes, count: int = 60) -> dict[str, bytes]:
    return {f"src/m{n}/README.md": fill * (MIB // 4) for n in range(count)}


async def ask(code: CodeWorld, text: str, source: UUID, readable: int) -> list[UUID]:
    """The assets found. Zoekt read at most ``readable`` bytes of content to choose them."""
    tapped = q.Tapped()
    found = await code.find(text, source, transport=tapped)
    loaded = [done.answer["Result"]["ContentBytesLoaded"] for done in tapped.of("/api/search")]
    assert loaded[0] <= readable
    assert all(size <= readable + 64 for size in loaded[1:])  # and where the lines of a file end
    return [hit.asset.id for hit in found.hits]


@pytest.mark.parametrize("path", ["README.md", "a"])
@pytest.mark.parametrize("fill", FILLS)
async def test_heavy_hidden_files_beside_a_visible_one(
    zoekt: CodeWorld, path: str, fill: str
) -> None:
    source = await zoekt.source()
    mixed = await shard(zoekt, source, 1, heavy(FILLS[fill]) | {path: VISIBLE}, [path])
    other = await shard(zoekt, source, 2, {"other.py": VISIBLE}, ["other.py"])
    await zoekt.until(source, {"r1": mixed.snapshot, "r2": other.snapshot})
    for text in (",", "0,0"):
        assert await ask(zoekt, text, source, len(VISIBLE)) == [other.assets["other.py"]]


@pytest.mark.parametrize("fill", FILLS)
async def test_heavy_hidden_files_in_their_own_repository(zoekt: CodeWorld, fill: str) -> None:
    source = await zoekt.source()
    made = [
        await shard(zoekt, source, 1, heavy(FILLS[fill]), ()),
        await shard(zoekt, source, 2, {"README.md": VISIBLE}, ["README.md"]),
        await shard(zoekt, source, 3, {"other.py": VISIBLE}, ["other.py"]),
    ]
    await zoekt.until(source, {f"r{one.repo}": one.snapshot for one in made})
    expected = {made[1].assets["README.md"], made[2].assets["other.py"]}
    for text in (",", "0,0"):
        assert set(await ask(zoekt, text, source, 2 * len(VISIBLE))) == expected


async def both_loaded(code: CodeWorld, name: str, snapshots: set[str]) -> None:
    """Wait until Zoekt searches shards of all ``snapshots`` of a repository."""
    body = {"Q": f"type:filename README r:^{name}$", "Opts": {"MaxDocDisplayCount": 500}}
    async with (
        asyncio.timeout(60),
        httpx.AsyncClient(base_url=code.zoekt_url, trust_env=False, timeout=60) as client,
    ):
        while True:
            answer = (await client.post("/api/search", json=body)).json()
            if {file["Version"] for file in answer["Result"]["Files"] or []} == snapshots:
                return
            await asyncio.sleep(0.2)


async def test_an_old_shard_that_an_interrupted_replacement_left(zoekt: CodeWorld) -> None:
    index = Path(services.require(services.ZOEKT_INDEX_DIR))
    source = await zoekt.source()
    files = {"README.md": VISIBLE, "z.txt": b"other text\n"}
    old = await shard(zoekt, source, 1, heavy(FILLS["matching"]) | files, files)
    await zoekt.until(source, {"r1": old.snapshot})
    (first,) = index.glob(f"{old.name}_v*.00000.zoekt")
    kept = zoekt.tmp / "old.zoekt"
    shutil.copyfile(first, kept)
    await delete(zoekt, [asset for path, asset in old.assets.items() if path not in files])
    new = await respool(zoekt, source, 1, files)
    await zoekt.until(source, {"r1": new})
    second = first.with_name(first.name.replace(".00000.", ".00001."))
    draft = second.with_suffix(".tmp")

    async def listed_as_new() -> bool:
        """One search for each text; whether Zoekt's list named the new snapshot for both."""
        tapped = q.Tapped()
        new_named = []
        for text in (",", "0,0"):
            found = await zoekt.find(text, source, transport=tapped)
            (listed,) = tapped.of("/api/list")[-1].answer["List"]["Repos"]
            new_named.append(listed["Repository"]["Branches"][0]["Version"] == new)
            if new_named[-1]:
                assert [hit.asset.id for hit in found.hits] == [old.assets["README.md"]]
            else:
                assert found == EMPTY  # the old one holds deleted files
        for done in tapped.of("/api/search"):
            assert done.answer["Result"]["ContentBytesLoaded"] <= sum(map(len, files.values()))
        return all(new_named)

    try:
        async with asyncio.timeout(90):
            # Zoekt names one of the two, by an order that is made anew when a shard is loaded.
            while True:
                shutil.copyfile(kept, draft)
                draft.rename(second)
                await both_loaded(zoekt, old.name, {old.snapshot, new})
                if await listed_as_new():
                    break
                await asyncio.sleep(0.5)
    finally:
        second.unlink(missing_ok=True)


async def test_a_search_that_runs_out_of_time_is_an_error(
    zoekt: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await zoekt.source()
    files = heavy(FILLS["matching"])
    made = await shard(zoekt, source, 1, files, files)
    await zoekt.until(source, {"r1": made.snapshot})
    monkeypatch.setattr(zoekt_client, "QUERY_TIMEOUT", 0.3)
    tapped = q.Tapped()
    with pytest.raises(CodeIndexUnavailable) as caught:
        await zoekt.find(",", source, transport=tapped)
    assert str(caught.value) == CodeIndexUnavailable.text
    assert tapped.of("/api/search")[-1].answer["Result"]["FilesSkipped"] > 0


async def test_more_matches_than_the_budget_are_no_error(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    files = {f"f{n:03d}.txt": b"needle\n" for n in range(700)}
    made = await shard(zoekt, source, 1, files, files)
    await zoekt.until(source, {"r1": made.snapshot})
    found = await zoekt.find("needle", source)
    assert (len(found.hits), found.more) == (50, True)
