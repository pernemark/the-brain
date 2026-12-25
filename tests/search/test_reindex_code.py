"""The ``reindex`` job over code (M12-4 criteria 7 and 11): real PostgreSQL, OpenSearch, Git
mirrors and Zoekt with its indexer. Synthetic data only."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from brain.core.engine_env import Env
from brain.search.code_spool import Draft
from brain.testing import services
from tests.search import code_support as c
from tests.search import reindex_support as s
from tests.search.combined_support import Both

pytestmark = pytest.mark.anyio

FILES = {b"a.txt": b"alpha needle\n", b"b.txt": b"beta\n"}
INDEX_DIR = "BRAIN_TEST_ZOEKT_INDEX_DIR"


def environment(both: Both) -> Env:
    world, code = both.world, both.code
    settings = world.make_settings(
        zoekt_url=code.zoekt_url,
        zoekt_spool_dir=str(code.spool),
        git_mirror_dir=str(code.mirrors),
    )
    return replace(world.env, settings=settings)


async def manifests(both: Both, source: Any) -> int:
    rows = await both.world.rows(
        "SELECT count(*) FROM code_index_snapshots WHERE source_id = %s", source
    )
    return int(rows[0][0])


async def test_a_lost_shard_is_repaired(both: Both, monkeypatch: pytest.MonkeyPatch) -> None:
    code = both.code
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.index(source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None
    name = c.repository_name(source, 1)
    shards = [p for p in Path(services.require(INDEX_DIR)).iterdir() if p.name.startswith(name)]
    assert shards
    for path in shards:
        os.unlink(path)
    # Zoekt's list still names the snapshot, as after an interrupted replacement.
    listed = c.scripted(listed={name: snapshot})
    with code.held_back():
        await code.run(source, listed)
        assert code.requests(source) == []

    seen: list[int] = []
    real = Draft.sync

    async def sync(draft: Draft) -> None:
        seen.append(await manifests(both, source))
        await real(draft)

    monkeypatch.setattr(Draft, "sync", sync)
    job = await s.request(both.world, source)
    await s.run(both.world, job, zoekt=c.scripted(listed={name: snapshot}), env=environment(both))

    assert seen == [1]
    assert await manifests(both, source) == 1
    await code.until(source, {"r1": snapshot})
    found = await code.find("needle", source)
    assert [hit.lines for hit in found.hits if hit.lines]
    assert any(p.name.startswith(name) for p in Path(services.require(INDEX_DIR)).iterdir())


async def test_a_repository_without_files_is_removed(both: Both) -> None:
    code = both.code
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.index(source)
    for path in FILES:
        await code.delete(source, 1, path)
    job = await s.request(both.world, source)
    await s.run(both.world, job, env=environment(both))
    assert await manifests(both, source) == 0
    await code.until(source, {})
