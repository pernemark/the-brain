"""A request left in the spool by a code index job that lost its session or its process is
replaced by the next job and purge (M12-78, issue #641). Real PostgreSQL, Git mirrors and spool;
Zoekt scripted, but for the last group, which runs the real one and its indexer. Synthetic data
only.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from brain.search import code_purge
from brain.search.code_index_job import index_code
from brain.search.code_purge import CodePurge, purge_code
from brain.search.code_spool import Draft, Spool
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from tests.core.lost_lock_support import ADVISORY, Gate, lost_lock
from tests.search.code_support import WAIT_SECONDS, CodeWorld, repository_name
from tests.search.test_code_index_unchanged import Seen, seen  # noqa: F401
from tests.search.test_code_index_unchanged import zoekt as serving
from tests.search.test_lost_locks import hits, writing

pytestmark = pytest.mark.anyio

CANARY = b"OLDER-CANARY"
KEPT, SECRET = b"kept.txt", b"secret.txt"
TEXT = b"needle kept\n"
HIDDEN = b"needle " + CANARY + b"\n"


class Killed(BaseException):
    """The process ends here: nothing after it runs, and the server rolls the job back."""


def take(code: CodeWorld, source: UUID) -> None:
    """What the indexer does with every request once it has worked on it."""
    for path in code.spool.glob(f"brain-{source}-*"):
        path.unlink()


def holding_canary(code: CodeWorld) -> list[str]:
    return [p.name for p in code.spool.iterdir() if p.is_file() and CANARY in p.read_bytes()]


def put(code: CodeWorld, source: UUID, repo: int, suffix: str) -> Path:
    made = code.spool / f"{repository_name(source, repo)}.{suffix}"
    made.touch()
    return made


async def newest(code: CodeWorld, source: UUID, repo: int = 1) -> str:
    found = await code.newest(source, repo)
    assert found is not None
    return found


async def add(code: CodeWorld, source: UUID, path: bytes, content: bytes, repo: int = 1) -> None:
    await code.repository(source, repo, {path: content})


async def drop(code: CodeWorld, source: UUID, path: bytes) -> None:
    """Deleted at the source and by a sync."""
    await code.mirror(source, 1, {path: None})
    await code.delete(source, 1, path)


async def lost_job(
    code: CodeWorld,
    source: UUID,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    transport: httpx.AsyncBaseTransport | None,
) -> str:
    """A job that puts its archive in place and commits nothing; the snapshot of the archive."""
    before = await code.newest(source, 1)
    with monkeypatch.context() as patch:
        if how == "lost session":
            gate = Gate()
            snapshots = writing(patch, gate)
            run = code.run(source, transport)
            async with lost_lock(code.connect.url, ADVISORY, run, gate) as task:
                pass
            assert isinstance(task.exception(), psycopg.OperationalError)
            made = snapshots[0]
        else:
            published: list[str] = []
            publish = Draft.publish

            def killed(draft: Draft, suffix: str) -> None:
                publish(draft, suffix)
                published.append(suffix.removesuffix(".tar"))
                raise Killed

            patch.setattr(Draft, "publish", killed)
            with pytest.raises(Killed):
                await code.run(source, transport)
            (made,) = published
    assert await code.newest(source, 1) == before != made  # its manifest is rolled back
    return made


async def whole_then_lost(
    code: CodeWorld, source: UUID, monkeypatch: pytest.MonkeyPatch, how: str
) -> tuple[str, str]:
    """Zoekt serves the newest manifest of one file completely, and a job that archived a second
    file is lost. The served and the older snapshot."""
    await add(code, source, KEPT, TEXT)
    await code.run(source, serving(source))
    served = await newest(code, source)
    take(code, source)
    await add(code, source, SECRET, HIDDEN)
    older = await lost_job(code, source, monkeypatch, how, whole(source, served))
    assert code.requests(source) == [f"r1.{older}.tar"]
    assert holding_canary(code)
    return served, older


def whole(source: UUID, served: str) -> Any:
    return serving(source, {"r1": [served]}, files=1)


async def purged(
    code: CodeWorld, source: UUID, served: str, *, enabled: bool = True, removed: bool = False
) -> CodePurge:
    env = code.env()
    client = ZoektClient(env.settings, whole(source, served))
    try:
        return await purge_code(env, client, source, "github", enabled=enabled, removed=removed)
    finally:
        await client.aclose()


# --- the next job (criterion 1) ------------------------------------------------------------------


@pytest.mark.parametrize(
    "left", ["lost session", "killed process", "stray delete", "beside the right one"]
)
async def test_the_next_job_replaces_an_older_request(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, left: str
) -> None:
    source = await code.source()
    if left == "stray delete":
        await add(code, source, KEPT, TEXT)
        await code.run(source, serving(source))
        served = await newest(code, source)
        take(code, source)
        put(code, source, 1, "delete")
        older = None
    else:
        how = "killed process" if left == "killed process" else "lost session"
        served, older = await whole_then_lost(code, source, monkeypatch, how)
        await drop(code, source, SECRET)
        if left == "beside the right one":
            put(code, source, 1, f"{served}.tar")

    async def searches() -> None:
        assert await hits(code, source, served, KEPT) == 1
        if older is not None:
            assert await hits(code, source, older, SECRET) == 0

    await searches()
    await code.run(source, whole(source, served))
    assert code.requests(source) == [f"r1.{served}.tar"]
    assert holding_canary(code) == []
    await searches()


# --- the purge (criterion 2) ---------------------------------------------------------------------


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside the right one"])
@pytest.mark.parametrize("how", ["lost session", "killed process"])
async def test_the_purge_replaces_an_older_archive(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, how: str, beside: bool
) -> None:
    source = await code.source()
    served, _ = await whole_then_lost(code, source, monkeypatch, how)
    await drop(code, source, SECRET)
    if beside:
        put(code, source, 1, f"{served}.tar")
    assert await purged(code, source, served) == CodePurge(1, 1)
    assert code.requests(source) == [f"r1.{served}.tar"]
    assert holding_canary(code) == []


async def test_the_purge_leaves_a_stray_delete_to_the_next_job(code: CodeWorld) -> None:
    """Accepted (M12-78 decision 6): no text is left by it."""
    source = await code.source()
    await add(code, source, KEPT, TEXT)
    await code.run(source, serving(source))
    served = await newest(code, source)
    take(code, source)
    put(code, source, 1, "delete")
    assert await purged(code, source, served) == CodePurge()
    assert code.requests(source) == ["r1.delete"]
    await code.run(source, whole(source, served))
    assert code.requests(source) == [f"r1.{served}.tar"]


@pytest.mark.parametrize("removed", [False, True], ids=["disabled", "removed"])
async def test_the_purge_of_a_stopped_source_asks_to_delete(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, removed: bool
) -> None:
    source = await code.source()
    served, _ = await whole_then_lost(code, source, monkeypatch, "lost session")
    found = await purged(code, source, served, enabled=False, removed=removed)
    assert found == CodePurge(1, 1)
    assert code.requests(source) == ["r1.delete"]
    assert holding_canary(code) == []


# --- what the purge has seen stays seen (criterion 4, without the indexer) -----------------------


@pytest.mark.parametrize("left", ["a file left", "no file, a manifest", "no file and no manifest"])
async def test_the_job_of_the_purge_knows_what_the_purge_saw(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, left: str
) -> None:
    """The older request goes after the purge's first look and before the job's, and Zoekt still
    names the newer snapshot. Mutation: ``purge_code`` does not hand the stale repositories on,
    or hands them on as ``force``."""
    source = await code.source()
    await add(code, source, KEPT, b"needle other\n", repo=2)
    if left != "no file and no manifest":
        await add(code, source, KEPT, TEXT)
    await code.run(source, serving(source))
    other = await newest(code, source, 2)
    served = await code.newest(source, 1)
    take(code, source)
    listed = {"r2": [other]}
    if left == "a file left":
        assert served is not None
        listed["r1"] = [served]
    scripted = serving(source, listed, files=1)
    await add(code, source, SECRET, HIDDEN)
    older = await lost_job(code, source, monkeypatch, "lost session", scripted)
    assert code.requests(source) == [f"r1.{older}.tar"]
    await drop(code, source, SECRET)
    if left != "a file left" and served is not None:
        await drop(code, source, KEPT)

    async def after_the_first_look(*given: Any, **named: Any) -> None:
        (code.spool / f"{repository_name(source, 1)}.{older}.tar").unlink()
        await index_code(*given, **named)

    monkeypatch.setattr(code_purge, "index_code", after_the_first_look)
    env = code.env()
    client = ZoektClient(env.settings, scripted)
    try:
        await purge_code(env, client, source, "github", enabled=True, removed=False)
    finally:
        await client.aclose()
    wanted = f"r1.{served}.tar" if left == "a file left" else "r1.delete"
    assert code.requests(source) == [wanted]


# --- ordinary work (criterion 6) -----------------------------------------------------------------


@pytest.mark.parametrize("where", ["served", "waiting"])
async def test_what_is_in_order_is_left_alone(
    code: CodeWorld,
    seen: Seen,  # noqa: F811
    where: str,
) -> None:
    source = await code.source()
    await add(code, source, KEPT, TEXT)
    await code.run(source, serving(source))
    served = await newest(code, source)
    if where == "served":
        take(code, source)
    requests = {p.name: p.stat().st_ino for p in code.spool.iterdir()}
    seen.events.clear()
    await code.run(source, whole(source, served) if where == "served" else serving(source))
    assert seen.events == []
    assert {p.name: p.stat().st_ino for p in code.spool.iterdir()} == requests


async def reindexed(code: CodeWorld, source: UUID, served: str) -> None:
    env = code.env()
    client = ZoektClient(env.settings, whole(source, served))
    try:
        await index_code(env, client, source, force=True)
    finally:
        await client.aclose()


async def test_a_reindex_archives_whatever_waits(code: CodeWorld) -> None:
    source = await code.source()
    await add(code, source, KEPT, TEXT)
    await code.run(source, serving(source))
    served = await newest(code, source)
    (waiting,) = code.spool.iterdir()
    with waiting.open("rb") as held:  # an open file keeps its inode from being used again
        await reindexed(code, source, served)
        assert code.requests(source) == [f"r1.{served}.tar"]
        assert waiting.stat().st_ino != os.fstat(held.fileno()).st_ino


async def test_a_repository_of_which_nothing_is_there_gets_no_request(code: CodeWorld) -> None:
    """A manifest alone: no file, no shard, no request. Also when everything is archived again."""
    source = await code.source()
    await add(code, source, KEPT, TEXT)
    await code.run(source, serving(source))
    take(code, source)
    await drop(code, source, KEPT)
    env = code.env()
    client = ZoektClient(env.settings, serving(source))
    try:
        await index_code(env, client, source, force=True)
    finally:
        await client.aclose()
    assert code.requests(source) == []
    assert await code.newest(source, 1) is None


# --- with Zoekt and its indexer (criterion 4) ----------------------------------------------------


def shards_hold_canary(source: UUID) -> bool:
    index = Path(services.require("BRAIN_TEST_ZOEKT_INDEX_DIR"))
    return any(CANARY in path.read_bytes() for path in index.glob(f"brain-{source}-*"))


@pytest.mark.parametrize("left", ["a file left", "no file left"])
@pytest.mark.parametrize("who", ["job", "purge"])
async def test_an_older_request_the_indexer_takes_during_the_run(
    zoekt: CodeWorld, monkeypatch: pytest.MonkeyPatch, who: str, left: str
) -> None:
    """The run has listed the older request and has its last answer from Zoekt, which names the
    newer snapshot. Only then the indexer gets the request, and the run goes on once it is gone."""
    code = zoekt
    source = await code.source()
    if left == "a file left":
        await add(code, source, KEPT, TEXT)
        await code.index(source)
    await add(code, source, SECRET, HIDDEN)
    real = code.spool
    aside = real / f".{uuid4().hex}"  # the indexer does not look into it
    aside.mkdir(mode=0o700)
    code.spool = aside
    older = await lost_job(code, source, monkeypatch, "lost session", None)
    code.spool = real
    request = f"{repository_name(source, 1)}.{older}.tar"
    await drop(code, source, SECRET)

    pending, unknown = Spool.pending, ZoektClient.unknown
    answers: list[None] = []
    last = 2 if who == "purge" else 1  # the purge asks, then the job of the purge

    def listed(spool: Spool, source_id: UUID) -> dict[str, frozenset[str]]:
        # The listing holds the older request, which the indexer cannot take before it has it.
        found = pending(spool, source_id)
        found["r1"] = found.get("r1", frozenset()) | {f"{older}.tar"}
        return found

    async def answered(client: ZoektClient, *given: Any) -> set[str]:
        found = await unknown(client, *given)
        answers.append(None)
        if len(answers) == last:
            (aside / request).rename(real / request)
            async with asyncio.timeout(WAIT_SECONDS):
                while (real / request).exists():
                    await asyncio.sleep(0.05)
            assert shards_hold_canary(source)  # the control
        return found

    with monkeypatch.context() as patch:
        patch.setattr(Spool, "pending", listed)
        patch.setattr(ZoektClient, "unknown", answered)
        if who == "job":
            await code.run(source)
        else:
            env = code.env()
            client = ZoektClient(env.settings)
            try:
                await purge_code(env, client, source, "github", enabled=True, removed=False)
            finally:
                await client.aclose()
    assert len(answers) == last
    aside.rmdir()
    async with asyncio.timeout(WAIT_SECONDS):
        while code.requests(source):
            await asyncio.sleep(0.05)
    assert not shards_hold_canary(source)
