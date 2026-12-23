"""M05-19 criteria 6 to 8, call by call: only a repository's own record says it is gone, a gone
repository has no item in the ``Discovery``, and a ``v3:git:`` resume without a mirror does not
sync. Synthetic repositories through the real mirror store's local transport; the API replayed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from uuid import uuid4

import pytest

from brain.connectors.github import ListingUnavailable
from brain.core.connector_api import Change, Checkpoint, MirrorFailed, MirrorStore, RateLimited
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.git_support import (
    GitRig,
    SyncRecorder,
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.rest_support import NOW, answer, ok
from tests.connectors.github.sync_support import (
    issues_url,
    no_threads,
    org_exchanges,
    org_url,
    pulls_url,
    record,
    repo_url,
    repos_url,
)
from tests.connectors.github.test_change_keys import file_id, with_threads

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

REPO, NEXT = 1001, 1002
ITEM = f"repo/{REPO}"
FILES = {b"a.md": b"a\n", b"b.md": b"b\n"}
AT_THREADS = Checkpoint(f"v3:thread:{REPO}:0")
RESET = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + 3600))))


async def remotes(tmp_path: Path) -> dict[str, Path]:
    found = {}
    for number in (REPO, NEXT):
        found[git_url(name_of(number))] = path = tmp_path / f"{number}.git"
        await repository(path, [FILES])
    return found


def fails(monkeypatch: pytest.MonkeyPatch, reason: str) -> SyncRecorder:
    """Every sync of ``REPO`` fails with ``MirrorFailed(reason)``."""

    async def before(_store: MirrorStore, key: str) -> None:
        if key == f"r{REPO}":
            raise MirrorFailed(reason)

    recorder = SyncRecorder(before=before)
    recorder.install(monkeypatch)
    return recorder


# The answers of the read that follows, none of which says that the repository is gone.
OTHER_ANSWERS: dict[str, Callable[[], list[Exchange]]] = {
    "200": lambda: [ok(repo_url(REPO), record(REPO))],
    "another-repository": lambda: [ok(repo_url(REPO), record(NEXT))],
    "another-owner": lambda: [ok(repo_url(REPO), record(REPO, owner_id=501))],
    # denied, and the organisation too (M05-23): nothing says which of the two it is
    "403": lambda: [answer(repo_url(REPO), 403), answer(org_url(), 403)],
    "500": lambda: [answer(repo_url(REPO), 500, times=3)],
}


def last_url(case: str) -> str:
    return org_url() if case == "403" else repo_url(REPO)


@pytest.mark.parametrize("method", ["changes", "discover"])
@pytest.mark.parametrize("reason", ["not_found", "denied"])
@pytest.mark.parametrize("case", list(OTHER_ANSWERS))
async def test_git_alone_never_says_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, reason: str, case: str
) -> None:
    """Criterion 6, Git."""
    fails(monkeypatch, reason)
    exchanges = [*org_exchanges([record(REPO)]), *OTHER_ANSWERS[case](), *no_threads(record(REPO))]
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    with pytest.raises(MirrorFailed) as raised:
        await call(built, method, None)
    assert raised.value.reason == reason
    assert repo_url(REPO) in built.urls()
    assert built.urls()[-1] == last_url(case)  # nothing is asked after it


@pytest.mark.parametrize("found_by", ["check", "not_found", "denied", "issues-404", "pulls-404"])
@pytest.mark.parametrize("method", ["changes", "discover"])
async def test_a_rate_limit_of_the_record_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, found_by: str
) -> None:
    """``docs/work/M05-21.md`` decision 6: the first read of the record meets the limit. It is
    raised in the place of the first error, with its time, and after the clean-up."""
    threads = found_by.endswith("404")
    exchanges = org_exchanges([record(REPO), record(NEXT)])
    if threads and method == "discover":
        exchanges.append(ok(repo_url(REPO), record(REPO)))  # the check after the sync
    if threads:
        exchanges += gone_listing(found_by.split("-")[0], 404)
    exchanges.append(answer(repo_url(REPO), 403, RESET))
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    if not threads:
        await built.store.sync(f"r{REPO}", git_url(name_of(REPO)), branches=["main"])
        assert await built.mirror(REPO) is not None
        if found_by != "check":
            fails(monkeypatch, found_by)
    with pytest.raises(RateLimited) as raised:
        await call(built, method, AT_THREADS if threads else None)
    assert type(raised.value) is RateLimited
    assert raised.value.retry_after == 3601  # RESET, and the client's own second
    assert raised.value.__cause__ is None
    assert built.urls()[-1] == repo_url(REPO)  # nothing is asked after it
    built.transport.assert_all_used()
    # a mirror goes where it goes for the first error, and none was synced at the threads
    assert (await built.mirror(REPO) is None) == (not threads or method == "changes")


@pytest.mark.parametrize("reason", ["git", "busy", "storage"])
@pytest.mark.parametrize("method", ["changes", "discover"])
async def test_other_git_failures_ask_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, reason: str
) -> None:
    fails(monkeypatch, reason)
    exchanges = [*org_exchanges([record(REPO)]), answer(repo_url(REPO), 404)]
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    with pytest.raises(MirrorFailed) as raised:
        await call(built, method, None)
    assert raised.value.reason == reason
    assert built.urls() == [org_url(), repos_url()]


def call(built: GitRig, method: str, at: Checkpoint | None) -> Awaitable[object]:
    if method == "discover":
        return built.connector.discover(built.source)
    return built.connector.changes(built.source, at)


def gone_listing(kind: str, status: int) -> list[Exchange]:
    """The thread listings, the one of ``kind`` answering ``status``."""
    if kind == "issues":
        return [answer(issues_url(REPO), status)]
    return [ok(issues_url(REPO), []), answer(pulls_url(REPO), status)]


@pytest.mark.parametrize("method", ["changes", "discover"])
@pytest.mark.parametrize("kind", ["issues", "pulls"])
@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("case", list(OTHER_ANSWERS))
async def test_a_thread_listing_alone_never_says_gone(
    tmp_path: Path, method: str, kind: str, status: int, case: str
) -> None:
    """Criterion 6, the thread listings."""
    exchanges = [*org_exchanges([record(REPO)]), *gone_listing(kind, status)]
    if method == "discover":
        exchanges.append(ok(repo_url(REPO), record(REPO)))  # the check after the sync
    exchanges += OTHER_ANSWERS[case]()
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    with pytest.raises(ListingUnavailable) as raised:
        await call(built, method, AT_THREADS)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert built.urls()[-1] == last_url(case)
    built.transport.assert_all_used()
    assert (await built.mirror(REPO) is None) == (method == "changes")  # none was synced there


async def test_no_request_is_added(tmp_path: Path) -> None:
    """Criterion 6: a pass and a listing in which nothing fails (as M05-20 changes the pass)."""
    values = [record(REPO), record(NEXT)]
    built = git_run(tmp_path, listing(*values, times=4), await remotes(tmp_path))
    inventory = [org_url(), repos_url()]

    def lists(number: int) -> list[str]:
        return [issues_url(number), pulls_url(number)]

    await built.connector.discover(built.source)
    assert built.urls() == [
        *inventory,
        *(url for n in (REPO, NEXT) for url in (repo_url(n), *lists(n))),
    ]
    before = len(built.urls())
    await drain(built.connector, built.source)
    assert built.urls()[before:] == [
        *inventory,
        repo_url(REPO),
        *lists(REPO),
        *[repo_url(NEXT)] * 2,  # its confirmation (M05-20) and its check
        *lists(NEXT),
    ]


# --- gone ------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("found_by", ["check", "not_found", "denied", "issues", "pulls"])
async def test_discover_leaves_it_out_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, found_by: str, status: int
) -> None:
    """Criterion 7: whatever was read before it was found gone, no item of it is listed, its
    collection is, and its mirror is gone. The next repository is listed in full."""
    gone = answer(repo_url(REPO), status)
    exchanges = org_exchanges([record(REPO), record(NEXT)])
    if found_by in ("issues", "pulls"):
        exchanges += [ok(repo_url(REPO), record(REPO)), *gone_listing(found_by, status)]
    elif found_by != "check":
        fails(monkeypatch, found_by)
    exchanges += [gone, ok(repo_url(NEXT), record(NEXT)), *no_threads(record(NEXT))]
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    found = await built.connector.discover(built.source)
    assert [c.external_id for c in found.collections] == [ITEM, f"repo/{NEXT}"]
    ids = [item.ref.external_id for item in found.items]
    assert not [i for i in ids if i == ITEM or i.startswith(f"{ITEM}/")]
    assert f"repo/{NEXT}" in ids
    assert f"repo/{NEXT}/file/a.md" in items_of(found, NEXT)
    assert await built.mirror(REPO) is None
    assert await built.mirror(NEXT) is not None
    built.transport.assert_all_used()


@pytest.mark.parametrize("found_by", ["check", "not_found", "denied"])
@pytest.mark.parametrize("synced", [False, True])
async def test_changes_passes_over_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, found_by: str, synced: bool
) -> None:
    """Decision 2: the batch of the sync ends at the threads, and the pass goes on. The mirror is
    removed, and nothing of the repository is reported ``deleted``."""
    served = await remotes(tmp_path)
    source_id = uuid4()
    values = [record(REPO), record(NEXT)]
    if synced:
        first = git_run(tmp_path, listing(*values), served, source_id=source_id)
        await first.connector.discover(first.source)
        assert await first.mirror(REPO) is not None
    if found_by != "check":
        fails(monkeypatch, found_by)
    exchanges = [
        *(e for _ in range(4) for e in org_exchanges(values)),
        answer(repo_url(REPO), 404, times=2),
        answer(issues_url(REPO), 404),
        ok(repo_url(NEXT), record(NEXT)),
        *no_threads(record(NEXT)),
    ]
    built = git_run(tmp_path, exchanges, served, source_id=source_id)
    batches = [await built.connector.changes(built.source, None)]
    assert batches[0].next_checkpoint == AT_THREADS
    assert await built.mirror(REPO) is None
    batches += await drain(built.connector, built.source, AT_THREADS.value)
    changes = [change for batch in batches for change in batch.changes]
    assert [c.external_id for c in changes][:2] == [ITEM, f"repo/{NEXT}"]
    assert not [c for c in changes if c.kind == "deleted"]
    assert batches[-1].complete


# --- criterion 8 -----------------------------------------------------------------------------


@pytest.mark.parametrize("suffix", ["", ":full"])
@pytest.mark.parametrize("count", [0, 1])
async def test_a_resume_without_a_mirror_does_not_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, suffix: str
) -> None:
    (head,) = await repository(tmp_path / f"{REPO}.git", [FILES])
    built = with_threads(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    lost = f"v3:git:{REPO}:-:{head}:{count}{suffix}"

    def ids(changes: Sequence[Change]) -> list[str]:
        return [change.external_id for change in changes]

    (batch,) = await drain(built.connector, built.source, lost)
    threads = [f"{ITEM}/issue/1", f"{ITEM}/pull/2"]
    assert ids(batch.changes) == threads
    assert recorder.keys() == []
    listed = await drain(built.connector, built.source)
    assert recorder.keys() == [f"r{REPO}"]
    assert ids([change for batch in listed for change in batch.changes]) == [
        ITEM,
        *(file_id(path) for path in FILES),
        f"{ITEM}/commit/{head}",
        *threads,
    ]
