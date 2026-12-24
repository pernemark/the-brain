"""The mirror step of the purge (M12-6 criterion 17, and 7 for a repository): real PostgreSQL and
local Git mirrors; a repository that returns goes through the GitHub connector and the real sync.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.connectors.github import GitHubConnector
from brain.core import git_mirror
from brain.core.catalog import assets
from brain.core.catalog.assets import Change
from brain.core.connector_api import ItemRef, Source
from brain.core.connector_errors import ConnectorError, MirrorFailed
from brain.core.git_mirror import MirrorStore
from brain.operations.purge_run import Report
from brain.permissions import collection_states
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, ZETA
from tests.operations.purge_support import expire, run_over
from tests.search.code_support import CodeWorld

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
FILES: dict[bytes, bytes | None] = {b"a.txt": b"synthetic\n"}


# --- one line of decision 8 each -----------------------------------------------------------------


@pytest.fixture
def code(db_url: str, tmp_path: Path) -> CodeWorld:
    return CodeWorld(db_url, tmp_path)


async def repository(
    code: CodeWorld, source: UUID, repo: int, *, collection: UUID | None = None
) -> None:
    """A mirror and the repository's own item."""
    await code.mirror(source, repo, FILES)
    await report(code, source, f"repo/{repo}", "added", collection)


async def report(
    code: CodeWorld, source: UUID, item: str, kind: Any, collection: UUID | None = None
) -> None:
    change = Change(source, item, kind, uuid4().hex, path=f"acme/{item}", collection_id=collection)
    async with code.connect() as conn:
        await assets.apply_change(conn, change)


async def keys(code: CodeWorld, source: UUID) -> set[str]:
    return set(await git_mirror.store_for_purge(code.settings(), source).keys())


async def purged(code: CodeWorld) -> Report:
    """One run without a code index."""
    return await run_over(code.env(zoekt_url=None, zoekt_spool_dir=None))


async def test_a_removed_source_loses_every_mirror(code: CodeWorld) -> None:
    source, second = await code.source(), await code.source()
    for repo in (1, 2):
        await repository(code, source, repo)
    await code.mirror(source, 3, FILES)  # no item
    await repository(code, second, 1)
    await code.execute(
        "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s", source
    )
    assert (await purged(code)).totals["mirrors"] == 0  # within the window
    await expire(code.connect.url)
    done = await purged(code)
    assert (done.problems, done.totals["mirrors"]) == ([], 3)
    assert await keys(code, source) == set()
    assert list((code.mirrors / str(source)).iterdir()) == []
    assert await keys(code, second) == {"r1"}


async def test_deleted_and_retired_repositories_lose_theirs(code: CodeWorld) -> None:
    source = await code.source()
    collection = await code.rows(
        "INSERT INTO collections (source_id, external_id, name) VALUES (%s, 'repo/2', 'two') "
        "RETURNING id",
        source,
    )
    for repo in (1, 3, 4):
        await repository(code, source, repo)
    await repository(code, source, 2, collection=collection[0][0])
    await code.mirror(source, 5, FILES)  # a first sync that has not committed
    for repo in (1, 4):
        await report(code, source, f"repo/{repo}", "deleted")
    await report(code, source, "repo/4/issue/1", "added")  # live below a deleted repository
    async with await psycopg.AsyncConnection.connect(code.connect.url, autocommit=True) as conn:
        await collection_states.retire(conn, collection[0][0])
    assert (await purged(code)).totals["mirrors"] == 0
    await expire(code.connect.url)
    done = await purged(code)
    assert (done.problems, done.totals["mirrors"]) == ([], 2)
    assert await keys(code, source) == {"r3", "r4", "r5"}
    assert (await purged(code)).totals["mirrors"] == 0


async def test_a_reinstated_repository_keeps_a_mirror_until_a_window_has_passed(
    code: CodeWorld,
) -> None:
    """Its tombstone was written by the purge, so its time is recent."""
    source = await code.source()
    ((collection,),) = await code.rows(
        "INSERT INTO collections (source_id, external_id, name) VALUES (%s, 'repo/1', 'one') "
        "RETURNING id",
        source,
    )
    await repository(code, source, 1, collection=collection)
    async with await psycopg.AsyncConnection.connect(code.connect.url, autocommit=True) as conn:
        await collection_states.retire(conn, collection)
        await expire(code.connect.url)
        await purged(code)
        await collection_states.reinstate(conn, collection)
    await code.mirror(source, 1, FILES)
    assert (await purged(code)).totals["mirrors"] == 0
    assert await keys(code, source) == {"r1"}
    await expire(code.connect.url)
    assert (await purged(code)).totals["mirrors"] == 1


async def test_a_mirror_that_cannot_be_removed_is_reported(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, second = sorted([await code.source(), await code.source()])
    for given, repo in ((source, 1), (source, 2), (second, 1)):
        await repository(code, given, repo)
        await report(code, given, f"repo/{repo}", "deleted")
    await expire(code.connect.url)
    real = MirrorStore.remove

    async def fails(self: MirrorStore, key: str) -> None:
        if (self.source_id, key) == (source, "r1"):
            raise MirrorFailed("storage")
        await real(self, key)

    monkeypatch.setattr(MirrorStore, "remove", fails)
    done = await purged(code)
    assert [(p.step, p.error, p.source_id) for p in done.problems] == [
        ("mirrors", "MirrorFailed", source)
    ]
    assert (await keys(code, source), await keys(code, second)) == ({"r1"}, set())
    monkeypatch.undo()
    assert (await purged(code)).totals["mirrors"] == 1


async def test_a_running_sync_is_waited_for_only_when_a_mirror_is_due(code: CodeWorld) -> None:
    """The check runs under the checkpoint lock: a repository that came back is live by then."""
    source = await code.source()
    for repo in (1, 2):
        await repository(code, source, repo)
    await code.execute(
        "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, now())", source
    )
    async with await psycopg.AsyncConnection.connect(code.connect.url) as syncing:
        lock = "SELECT 1 FROM sync_checkpoints WHERE source_id = %s FOR UPDATE"
        await syncing.execute(lock, (source,))
        async with asyncio.timeout(20):
            assert (await purged(code)).problems == []  # nothing is due: no wait
        await syncing.rollback()
        await report(code, source, "repo/1", "deleted")
        await expire(code.connect.url)
        assert (await purged(code)).totals["mirrors"] == 1
        await code.mirror(source, 1, FILES)
        await syncing.execute(lock, (source,))
        run = asyncio.create_task(purged(code))
        waiting = (
            "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
            "AND datname = current_database()"
        )
        while not await code.rows(waiting):
            assert not run.done()
            await asyncio.sleep(0.02)
        change = Change(source, "repo/1", "added", uuid4().hex, path="acme/one")
        await assets.apply_change(syncing, change)
        await syncing.commit()
        done = await run
    assert (done.problems, done.totals["mirrors"]) == ([], 0)
    assert await keys(code, source) == {"r1", "r2"}


# --- through the connector -----------------------------------------------------------------------


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, only=[ALPHA, ZETA]) as made:
        made.remotes.push(ALPHA, made.remotes.alpha["first"])
        yield made


def mirrored(tmp_path: Path, rig: OrgRig) -> set[str]:
    names = (path.name for path in (tmp_path / "mirrors" / str(rig.source_id)).iterdir())
    return {name.removesuffix(".git") for name in names if re.fullmatch(r"r\d+\.git", name)}


async def purge(rig: OrgRig, tmp_path: Path) -> Report:
    settings = rig.settings.model_copy(update={"git_mirror_dir": tmp_path / "mirrors"})
    return await run_over(dataclasses.replace(rig.env, settings=settings))


async def away(rig: OrgRig) -> Any:
    """``ALPHA`` is gone at the source, deleted by a reconcile and past the window."""
    alpha = rig.model.repos.pop(ALPHA)
    await rig.reconcile()
    await expire(rig.url)
    return alpha


async def test_a_purged_repository_returns_whole(rig: OrgRig, tmp_path: Path) -> None:
    """Criterion 7: with an unmoved head, after one sync."""
    await rig.sync()
    before = await rig.live(f"{ITEM}")
    assert any("/file/" in item for item in before)
    alpha = await away(rig)
    done = await purge(rig, tmp_path)
    assert (done.problems, done.totals["mirrors"]) == ([], 1)
    assert mirrored(tmp_path, rig) == {f"r{ZETA}"}
    rig.model.repos[ALPHA] = alpha
    await rig.sync()
    assert await rig.live(ITEM) == before
    for item in before:
        assert await rig.visible(item, team(10)), item
        assert not await rig.visible(item), item


async def collection_of(rig: OrgRig, item: str) -> UUID:
    found = await rig.one(
        "SELECT id FROM collections WHERE source_id = %s AND external_id = %s", rig.source_id, item
    )
    return UUID(str(found))


async def test_a_retired_repository_that_the_source_still_lists(
    rig: OrgRig, tmp_path: Path
) -> None:
    """Cloned again by the next sync, invisible, and removed again; once it is deleted at its
    source too, no mirror is left after the next run."""
    await rig.sync()
    items = await rig.live(ITEM)
    collection = await collection_of(rig, ITEM)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await collection_states.retire(conn, collection)
    await expire(rig.url)
    assert (await purge(rig, tmp_path)).totals["mirrors"] == 1
    for _ in range(2):
        await rig.sync()
        assert f"r{ALPHA}" in mirrored(tmp_path, rig)
        assert await rig.live(ITEM) == set()
        for item in items:
            assert not await rig.visible(item, team(10)), item
        assert (await purge(rig, tmp_path)).totals["mirrors"] == 1
        assert f"r{ALPHA}" not in mirrored(tmp_path, rig)
    await rig.sync()
    del rig.model.repos[ALPHA]
    await rig.reconcile()
    await purge(rig, tmp_path)
    assert f"r{ALPHA}" not in mirrored(tmp_path, rig)


@pytest.mark.parametrize("first", ["purge", "sync"])
async def test_a_repository_returns_while_the_purge_runs(
    rig: OrgRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    await rig.sync()
    before = await rig.live(ITEM)
    rig.model.repos[ALPHA] = await away(rig)
    held, go = asyncio.Event(), asyncio.Event()
    one: asyncio.Task[Any]
    two: asyncio.Task[Any]

    async def pause() -> None:
        if not held.is_set():
            held.set()
            await go.wait()

    if first == "purge":
        real = MirrorStore.remove

        async def remove(self: MirrorStore, key: str) -> None:
            await pause()  # under the checkpoint lock
            await real(self, key)

        monkeypatch.setattr(MirrorStore, "remove", remove)
        one = asyncio.create_task(purge(rig, tmp_path))
        await asyncio.wait_for(held.wait(), 30)
        two = asyncio.create_task(rig.sync())
    else:
        mirror = MirrorStore.sync

        async def synced(self: MirrorStore, *given: Any, **named: Any) -> Any:
            found = await mirror(self, *given, **named)
            await pause()  # the mirror is there, the catalog not yet
            return found

        monkeypatch.setattr(MirrorStore, "sync", synced)
        one = asyncio.create_task(rig.sync())
        await asyncio.wait_for(held.wait(), 30)
        two = asyncio.create_task(purge(rig, tmp_path))
    await asyncio.wait([one, two], timeout=1)
    go.set()
    for made in (one, two):
        done = await made
        assert done is None or done.problems == []
    if await rig.live(ITEM) != before:  # the sync before the purge's batch: the next one
        await rig.sync()
    assert await rig.live(ITEM) == before
    assert f"r{ALPHA}" in mirrored(tmp_path, rig)
    for item in before:
        assert await rig.visible(item, team(10)), item


async def test_a_reconcile_that_loses_the_mirror(
    rig: OrgRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between its listing and its first fetch of a file: it deletes no item, and the next one
    completes."""
    await rig.sync()
    await rig.reconcile()  # it lists the items that cannot be fetched too
    before = await rig.live(ITEM)
    others = await rig.live(f"repo/{ZETA}")
    rig.model.repos[ALPHA] = await away(rig)
    real = GitHubConnector.fetch
    lost: list[int] = []

    async def fetch(self: GitHubConnector, source: Source, ref: ItemRef) -> Any:
        if not lost and "/file/" in ref.external_id:
            lost.append((await purge(rig, tmp_path)).totals["mirrors"])
        return await real(self, source, ref)

    with monkeypatch.context() as patched:
        patched.setattr(GitHubConnector, "fetch", fetch)
        with contextlib.suppress(ConnectorError):  # a failed run is retried
            await rig.reconcile()
    assert lost
    assert await rig.live(f"repo/{ZETA}") == others
    await rig.reconcile()
    await rig.sync()
    assert await rig.live(ITEM) == before
    for item in before:
        assert await rig.visible(item, team(10)), item
