"""M05-12 criterion 5: each cycle of issue #257 is applied by the engine, on real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.testing import services
from brain.testing.fake_git import Content
from brain.testing.postgres import temporary_database
from tests.connectors.github.cycle_support import REPO, Cycle, cycle
from tests.connectors.github.git_support import git, repository  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

F = paths.file_id(REPO, b"f.md")
KEEP: dict[bytes, Content] = {b"keep.md": b"keep\n"}


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def built(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Cycle]:
    async with cycle(engine_url, tmp_path, monkeypatch) as made:
        yield made


async def test_delete_re_add_reset_to_the_deleting_head(built: Cycle) -> None:
    h1, h2, h3 = await repository(
        built.remote,
        [KEEP | {b"f.md": b"A\n"}, {b"f.md": None}, {b"f.md": b"C\n"}],
    )
    await built.passes(F, h1)
    await built.passes(F, h2)
    await built.passes(F, h3)
    assert await built.holds(F, b"C\n")
    assert not await built.deleted(F)
    await built.passes(F, h2)
    assert await built.deleted(F)


async def test_content_a_c_reset_to_a(built: Cycle) -> None:
    h1, h3 = await repository(built.remote, [KEEP | {b"f.md": b"A\n"}, {b"f.md": b"C\n"}])
    await built.passes(F, h1)
    await built.passes(F, h3)
    assert await built.holds(F, b"C\n")
    await built.passes(F, h1)
    assert await built.holds(F, b"A\n")


async def test_branch_deleted_re_created_deleted(built: Cycle) -> None:
    (h1,) = await repository(built.remote, [KEEP | {b"f.md": b"A\n"}])
    await built.passes(F, h1)
    await built.passes(F, None)
    assert await built.deleted(F)
    await built.passes(F, h1)
    assert not await built.deleted(F)
    assert await built.holds(F, b"A\n")
    await built.passes(F, None)
    assert await built.deleted(F)


async def test_a_commit_item_reconcile_deleted(built: Cycle) -> None:
    h1, h2 = await repository(built.remote, [KEEP, {b"g.md": b"g\n"}])
    commit = paths.commit_id(REPO, h2)
    built.point(h1)
    await built.rig.sync()
    await built.passes(commit, h2)
    built.point(h1)
    await built.rig.reconcile()
    assert await built.deleted(commit)
    await built.passes(commit, h2)
    assert not await built.deleted(commit)
