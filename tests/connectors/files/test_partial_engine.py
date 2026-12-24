"""The note of a share's source through the real engine on PostgreSQL (``docs/work/M12-44.md``
criterion 4). Synthetic trees only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.walk_seam import empty, fill, small_directories, tree
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def _partial(rig: Rig) -> list[bool]:
    rows = await rig.rows(
        "SELECT partial FROM coverage_sources WHERE source_id = %s", rig.source_id
    )
    return [row[0] for row in rows]


@pytest.mark.parametrize("kind", ["sync", "reconcile"])
async def test_the_note_of_a_share_with_a_directory_over_the_limit(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    tree(open_root, "d/a", "beside")
    small_directories(monkeypatch)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        run = rig.sync if kind == "sync" else rig.reconcile
        await rig.sync()
        assert await _partial(rig) == [False]
        fill(open_root / "d")
        await run()
        assert await _partial(rig) == [True]
        empty(open_root / "d")
        await run()
        assert await _partial(rig) == [False]
