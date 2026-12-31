"""M05-21 criteria 8, 9 and 12: a sync and a reconcile that cost more than one request budget.

Real PostgreSQL, the real queue, worker and handlers, over the synthetic organisation. Visibility is
decided only through ``brain.permissions``. The limit starts after a number of requests and ends
when the clock passes its reset.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from itertools import pairwise
from pathlib import Path

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.core import group_size_calc
from brain.testing import services
from brain.testing.fake_git import Content, add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.github.budget_support import (
    Budget,
    ItemReads,
    complete,
    complete_job,
    enqueue,
    limited_attempt,
    outcome,
    stored,
)
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, Thread

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
TEAM = team(10)
FILES = [f"many/f{n:03d}.md".encode() for n in range(100)]
PRIVATE_FILE = 8  # requests of a file of a private repository whose team has a team below it
OWN = 4 + 1 + 2  # a pass's own: two organisations, the check after the sync, the thread listings


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path / "rig", monkeypatch, only=(ALPHA,)) as made:
        made.transport.page = 100
        yield made


@pytest.fixture
def reads(rig: OrgRig, monkeypatch: pytest.MonkeyPatch) -> ItemReads:
    found = ItemReads()
    found.install(rig, monkeypatch)
    return found


def file(name: bytes) -> str:
    return paths.file_id(ALPHA, name)


async def push(rig: OrgRig, *commits: dict[bytes, Content | None]) -> str:
    return (await add_commits(rig.remotes.paths[ALPHA], list(commits)))[-1]


async def before_the_budget(rig: OrgRig) -> str:
    """``ALPHA`` synced with a hundred files, and then every one of them edited."""
    await push(rig, dict.fromkeys(FILES, b"first\n"))
    await rig.sync()
    return await push(rig, {name: b"edited " + name for name in FILES})


async def test_a_hundred_changed_files(
    rig: OrgRig, reads: ItemReads, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three attempts: half of the first Git batch, all of it, and what is behind it. A file is
    written when its group of 50 has its yes (``docs/work/M12-100.md`` decisions 3 and 8): what was
    read after the last question before the limit is read again. Mutation: the package's own class
    raised."""
    head = await before_the_budget(rig)
    old = {name: await rig.current_revision(file(name)) for name in FILES}
    reads.clear()
    # the inventory and the check are read before the first Git batch
    # a replay costs what the first read did, and each group one question more
    budget = Budget(rig, size=100 * PRIVATE_FILE + 8, left=60 * PRIVATE_FILE)
    rig.transport.limited = budget.meets
    rest = [file(name) for name in FILES[60:]]
    unread = await stored(rig, *rest)
    job_id = await enqueue(rig, "sync", budget.now)

    first = await limited_attempt(rig, budget, job_id)
    done = [name for method, name in reads.answered if method == "permissions"]
    assert 50 < len(done) <= 60  # one group and part of the next
    assert done == [file(name) for name in FILES[: len(done)]]
    for name in (FILES[0], FILES[49]):
        assert await rig.current_revision(file(name)) != old[name]
    assert await stored(rig, *rest) == unread
    for name in (FILES[0], FILES[len(done)], FILES[-1]):
        assert await rig.visible(file(name), TEAM)
        assert not await rig.visible(file(name), user(99))
    committed = await rig.checkpoint()
    assert committed is not None
    assert committed.endswith(f":{head}:0")

    budget.now = first.run_after
    second = await limited_attempt(rig, budget, job_id)
    assert await rig.checkpoint() == committed.removesuffix(":0") + ":100"  # it advanced
    for name in FILES:
        assert await rig.current_revision(file(name)) != old[name]

    budget.now = second.run_after
    reads.clear()
    await complete_job(rig, budget, job_id)
    assert not [name for _, name in reads.asked if "/file/" in name]
    ended = await outcome(rig)

    with temporary_database(services.database_url()) as url:
        async with org_rig(url, tmp_path / "twin", monkeypatch, only=(ALPHA,)) as twin:
            twin.transport.page = 100
            assert await before_the_budget(twin) == head
            await twin.sync()
            assert await outcome(twin) == ended


async def test_more_threads_than_one_budget(rig: OrgRig, reads: ItemReads) -> None:
    """A thread that was applied is a replay: each attempt starts where the last one ended.
    Mutation: the bound on Git changes applied to threads."""
    threads = rig.model.repos[ALPHA].threads
    threads.clear()
    threads.update({n: Thread("issue", f"Synthetic {n}", comments=0) for n in range(1, 131)})
    await rig.sync()
    rig.model.touch()
    reads.clear()
    # about 68 threads: issue, comments and binding, and the evidence of the repository; a window
    # that does not reach a question after 50 records nothing (``docs/work/M12-100.md`` decision 3)
    size = 700
    budget = Budget(rig, size=size, left=size)
    before = len(rig.transport.sent)
    await complete(rig, budget, "sync", limited=2)
    asked = [hop.url for hop in rig.transport.sent[before:]]
    listed = [url for url in asked if f"/repositories/{ALPHA}/issues?" in url]
    # all the threads are in one batch, so an attempt reads their listing once (two full pages)
    assert len(listed) == 3 * 2
    read = [name for method, name in reads.answered if method == "permissions"]
    names = [f"{ITEM}/issue/{n}" for n in range(1, 131)]
    threads_read = [name for name in read if "/issue/" in name]
    assert list(dict.fromkeys(threads_read)) == names  # in order
    numbers = [int(name.rsplit("/", 1)[1]) for name in threads_read]
    again = [b for a, b in pairwise(numbers) if b <= a]
    # each attempt begins behind the last group that was written: the second asks for 12, then 24
    # at once (``docs/work/M12-116.md``), and meets the limit in the group after those
    assert again == [51, 87]
    fetched = [name for method, name in reads.asked if method == "fetch" and "/issue/" in name]
    assert len(fetched) <= len(threads_read) + 2  # the one that met the limit, once an attempt


async def test_threads_that_fetch_finds_gone(rig: OrgRig, reads: ItemReads) -> None:
    """Their deletion has a key that the listing does not name, so each new attempt fetches them
    again, and an attempt never does so twice."""
    threads = rig.model.repos[ALPHA].threads
    threads.clear()
    threads.update({n: Thread("issue", f"Synthetic {n}", comments=0) for n in range(1, 41)})
    await rig.sync()
    gone = [f"{ITEM}/issue/{n}" for n in (1, 2, 3)]
    rig.model.touch()
    rig.model.thread_404 |= {(ALPHA, n) for n in (1, 2, 3)}
    reads.clear()
    budget = Budget(rig, size=170, left=170)  # a thread that is there costs 9 (M05-22)
    rig.transport.limited = budget.meets
    job_id = await enqueue(rig, "sync", budget.now)
    # groups of 50 and 12 do not fit a window of 170 requests; later attempts ask fewer at once
    # (``docs/work/M12-116.md``), so the job ends within its five attempts
    for number in (1, 2, 3, 4):
        budget.now = (await limited_attempt(rig, budget, job_id)).run_after
        assert all([(await rig.asset(name))[2] for name in gone])
        assert [reads.asked.count(("fetch", name)) for name in gone] == [number] * 3
    await complete_job(rig, budget, job_id)
    assert [reads.asked.count(("fetch", name)) for name in gone] == [5] * 3
    assert max(reads.requests[name] for name in gone) <= 5 * 2
    assert await rig.live(f"{ITEM}/issue/") == {f"{ITEM}/issue/{n}" for n in range(4, 41)}


@pytest.mark.parametrize("revoked", [False, True])
async def test_changed_then_deleted(
    rig: OrgRig, reads: ItemReads, monkeypatch: pytest.MonkeyPatch, revoked: bool
) -> None:
    """A file changed before the limit and deleted by the push after it, with and without the
    team's access taken at the same time."""
    monkeypatch.setattr(group_size_calc, "MOST", 1)  # each file is asked and written by itself
    names = [b"many/a.md", b"many/b.md", b"many/c.md"]
    victim = file(names[0])
    await push(rig, dict.fromkeys(names, b"first\n"))
    await rig.sync()
    first = await rig.current_revision(victim)
    await push(rig, dict.fromkeys(names, b"second\n"))
    second = ("git:" + paths.blob_id(b"second\n", 40), "fetched")
    # one file with its question, and half of the next
    budget = Budget(rig, size=5000, left=OWN + PRIVATE_FILE + 1 + 3)
    rig.transport.limited = budget.meets
    job_id = await enqueue(rig, "sync", budget.now)
    budget.now = (await limited_attempt(rig, budget, job_id)).run_after
    assert first != second
    assert await rig.current_revision(victim) == second
    assert await rig.current_revision(file(names[1])) == first
    assert await rig.visible(victim, TEAM)

    await push(rig, {names[0]: None, names[2]: b"third\n"})
    if revoked:
        rig.model.repos[ALPHA].teams = []
    # the attempt goes on with the list of its checkpoint, which does not name the deletion yet
    await complete_job(rig, budget, job_id)
    assert await rig.current_revision(victim) == second
    assert await rig.visible(victim, TEAM) is not revoked
    assert await rig.visible(victim, user(7))
    assert not await rig.visible(victim, user(99))

    # the pass that lists it meets the limit too, at the first item that has to be read
    budget.left, budget.reset = OWN, None
    job_id = await enqueue(rig, "sync", budget.now)
    budget.now = (await limited_attempt(rig, budget, job_id)).run_after
    assert (await rig.asset(victim))[2]
    assert not await rig.visible(victim, TEAM, user(7))
    assert await rig.current_revision(file(names[2])) == second
    await complete_job(rig, budget, job_id)
    assert (await rig.asset(victim))[2]
    assert not await rig.visible(victim, TEAM, user(7))
    assert file(names[1]) in await rig.live()


async def test_a_reconcile_over_its_budget(rig: OrgRig, reads: ItemReads) -> None:
    """Criterion 9. The repository item and one read for the files and the commit fit; the threads
    do not (M05-22). Mutation: the package's own class raised, which hides what was not read."""
    await rig.sync()
    items = sorted(await rig.live())
    rig.model.repos[ALPHA].teams = []  # a revocation
    kept = await stored(rig, *items)
    reads.clear()
    budget = Budget(rig, size=5000, left=OWN + 2 * 3)
    rig.transport.limited = budget.meets
    job_id = await enqueue(rig, "reconcile", budget.now)
    job = await limited_attempt(rig, budget, job_id)

    read = [name for method, name in reads.answered if method == "permissions"]
    assert 3 <= len(read) < len(items)
    for name in read:
        assert not await rig.visible(name, TEAM)
        assert await rig.visible(name, user(7))
    unread = [name for name in items if name not in read]
    now = await stored(rig, *unread)
    assert now == {name: kept[name] for name in unread}
    for name in unread:
        assert await rig.visible(name, TEAM)
    assert await rig.live() >= set(items)

    budget.now = job.run_after
    await complete_job(rig, budget, job_id)
    for name in items:
        assert not await rig.visible(name, TEAM)
        assert await rig.visible(name, user(7))
