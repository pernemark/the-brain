"""M05-23 criteria 6 to 10, call by call: when a repository counts as denied, what ``discover``
lists of it and what ``changes`` withdraws. Synthetic repositories through the real mirror store's
local transport; the API replayed."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from brain.connectors.github import ListingUnavailable, sync_errors
from brain.connectors.github import RateLimited as ClientRateLimited
from brain.connectors.github import unknown_policy as fail
from brain.core.connector_api import (
    MAX_KNOWN_PAGE,
    Change,
    ChangeBatch,
    Discovery,
    ItemDenied,
    ItemRef,
    KnownItems,
    KnownItemsUnavailable,
    MirrorFailed,
    PermissionUnknown,
)
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.git_support import (
    GitRig,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    name_of,
    off,
    repository,
)
from tests.connectors.github.rest_support import answer, ok
from tests.connectors.github.sync_support import (
    issues_url,
    no_threads,
    org_exchanges,
    org_object,
    org_url,
    pulls_url,
    record,
    repo_url,
    run,
)
from tests.connectors.github.test_gone_repository import (
    AT_THREADS,
    FILES,
    ITEM,
    NEXT,
    REPO,
    RESET,
    call,
    fails,
    remotes,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

METHODS = ["changes", "discover"]
SYNC_WAYS = ["check", "not_found", "denied"]
THREAD_WAYS = [f"{kind}-{status}" for kind in ("issues", "pulls") for status in (403, 404, 410)]
WAYS = SYNC_WAYS + THREAD_WAYS
Answers = Callable[[], list[Exchange]]


def met(monkeypatch: pytest.MonkeyPatch, method: str, way: str) -> list[Exchange]:
    """What is answered up to the first 403 of the record, which it ends with."""
    denied = answer(repo_url(REPO), 403)
    if way in SYNC_WAYS:
        if way != "check":
            fails(monkeypatch, way)
        return [denied]
    kind, status = way.split("-")
    found = [ok(repo_url(REPO), record(REPO))] if method == "discover" else []
    if kind == "pulls":
        found.append(ok(issues_url(REPO), []))
    listing = issues_url(REPO) if kind == "issues" else pulls_url(REPO)
    return [*found, answer(listing, int(status)), denied]


def rest() -> list[Exchange]:
    """The next repository, read in full."""
    return [ok(repo_url(NEXT), record(NEXT)), *no_threads(record(NEXT))]


async def rig(tmp_path: Path, answers: Sequence[Exchange]) -> GitRig:
    listed = org_exchanges([record(REPO), record(NEXT)])
    return git_run(tmp_path, [*listed, *answers, *rest()], await remotes(tmp_path))


async def ask(built: GitRig, method: str, way: str) -> object:
    return await call(built, method, AT_THREADS if way in THREAD_WAYS else None)


def reads(built: GitRig) -> int:
    """The record and organisation reads, but the inventory's own and those of the next one."""
    return sum(url in (repo_url(REPO), org_url()) for url in built.urls()) - 1


# --- criterion 6: the table of decision 1 ----------------------------------------------------


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("way", WAYS)
async def test_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, way: str
) -> None:
    exchanges = met(monkeypatch, method, way)
    exchanges += [ok(org_url(), org_object()), answer(repo_url(REPO), 403)]
    built = await rig(tmp_path, exchanges)
    found = await ask(built, method, way)
    assert reads(built) == 3 + (method == "discover" and way in THREAD_WAYS)  # criterion 7
    assert await built.mirror(REPO) is None
    if isinstance(found, Discovery):
        assert found.partial
        assert [c.external_id for c in found.collections] == [ITEM, f"repo/{NEXT}"]
        assert not items_of(found, REPO)  # the catalog holds nothing of it
        assert ITEM not in {item.ref.external_id for item in found.items}
        assert f"repo/{NEXT}/file/a.md" in items_of(found, NEXT)
        built.transport.assert_all_used()
        return
    assert isinstance(found, ChangeBatch)
    assert found.partial
    assert not found.complete
    if way in SYNC_WAYS:  # the batch ends after the sync, and its repository change is withdrawn
        assert found.next_checkpoint == AT_THREADS
        assert found.changes == ()
    else:  # the pass goes on
        assert [change.external_id for change in found.changes] == [f"repo/{NEXT}"]


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("status", [404, 410])
async def test_gone_at_the_second_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, way: str, status: int
) -> None:
    exchanges = met(monkeypatch, method, way)
    exchanges += [ok(org_url(), org_object()), answer(repo_url(REPO), status)]
    await is_gone(await rig(tmp_path, exchanges), method, way)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("way", ["issues-403", "pulls-403"])
@pytest.mark.parametrize("status", [404, 410])
async def test_a_denied_listing_and_a_gone_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, way: str, status: int
) -> None:
    """The amendment of decision 1: the record says gone, so it is gone (M05-19)."""
    exchanges = [*met(monkeypatch, method, way)[:-1], answer(repo_url(REPO), status)]
    built = await rig(tmp_path, exchanges)
    await is_gone(built, method, way)
    assert built.urls().count(org_url()) == 1  # nothing more is asked


async def is_gone(built: GitRig, method: str, way: str) -> None:
    found = await ask(built, method, way)
    assert await built.mirror(REPO) is None
    if isinstance(found, Discovery):
        assert not found.partial
        assert not items_of(found, REPO)
        assert items_of(found, NEXT)
        return
    assert isinstance(found, ChangeBatch)
    assert not found.partial
    if way in SYNC_WAYS:
        assert found.next_checkpoint == AT_THREADS
        assert [change.external_id for change in found.changes] == [ITEM]  # as M05-19
    else:
        assert [change.external_id for change in found.changes] == [f"repo/{NEXT}"]


def org_ok() -> Exchange:
    return ok(org_url(), org_object())


UNDECIDED: dict[str, Answers] = {
    "org-403": lambda: [answer(org_url(), 403)],
    "org-404": lambda: [answer(org_url(), 404)],
    "org-401": lambda: [answer(org_url(), 401, times=2)],
    "org-500": lambda: [answer(org_url(), 500, times=3)],
    "org-other-id": lambda: [ok(org_url(), org_object(org_id=501))],
    "record-200": lambda: [org_ok(), ok(repo_url(REPO), record(REPO))],
    "record-another": lambda: [org_ok(), ok(repo_url(REPO), record(NEXT))],
    "record-401": lambda: [org_ok(), answer(repo_url(REPO), 401, times=2)],
    "record-500": lambda: [org_ok(), answer(repo_url(REPO), 500, times=3)],
}


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("case", list(UNDECIDED))
async def test_anything_else_is_the_first_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, way: str, case: str
) -> None:
    built = await rig(tmp_path, [*met(monkeypatch, method, way), *UNDECIDED[case]()])
    expected = ListingUnavailable if way in THREAD_WAYS else MirrorFailed
    with pytest.raises(ItemDenied if way == "check" else expected) as raised:
        await ask(built, method, way)
    if isinstance(raised.value, MirrorFailed):
        assert raised.value.reason == way
    assert raised.value.__cause__ is None
    assert built.urls()[-1] == (org_url() if case.startswith("org") else repo_url(REPO))
    assert not built.transport.unexpected


LIMITED: dict[str, Answers] = {
    "org": lambda: [answer(org_url(), 403, RESET)],
    "record": lambda: [org_ok(), answer(repo_url(REPO), 403, RESET)],
}


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("case", list(LIMITED))
async def test_a_rate_limit_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, way: str, case: str
) -> None:
    built = await rig(tmp_path, [*met(monkeypatch, method, way), *LIMITED[case]()])
    with pytest.raises(ClientRateLimited) as raised:
        await ask(built, method, way)
    assert raised.value.retry_after == 3601  # RESET, and the client's own second
    if way in SYNC_WAYS:  # the clean-up is done first
        assert await built.mirror(REPO) is None


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("way", ["issues-403", "pulls-403"])
async def test_a_readable_record_does_not_explain_a_denied_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, way: str
) -> None:
    exchanges = [*met(monkeypatch, method, way)[:-1], ok(repo_url(REPO), record(REPO))]
    built = await rig(tmp_path, exchanges)
    with pytest.raises(ListingUnavailable):
        await ask(built, method, way)
    assert built.urls().count(org_url()) == 1


# --- decision 4: what is withdrawn -----------------------------------------------------------


async def test_withdrawn_without_a_git_target(tmp_path: Path) -> None:
    """No sync runs, so the repository change and the threads are in one batch."""
    value = record(REPO, default_branch=None)
    exchanges = [
        *org_exchanges([value, off(NEXT)]),
        answer(issues_url(REPO), 403),
        answer(repo_url(REPO), 403),
        org_ok(),
        answer(repo_url(REPO), 403),
    ]
    built = git_run(tmp_path, exchanges)
    batch = await built.connector.changes(built.source, None)
    assert [change.external_id for change in batch.changes] == [f"repo/{NEXT}"]
    assert batch.partial
    assert batch.complete


async def test_git_changes_are_withdrawn_but_no_deletion(tmp_path: Path) -> None:
    """The Git list and the threads that are denied are in one batch: a file would be recorded
    denied, a deletion needs no read. Keys are still chained to the right change."""
    path = tmp_path / f"{REPO}.git"
    first, second = await repository(path, [FILES, {b"a.md": None, b"new.md": b"new\n"}])
    values = [record(REPO), off(NEXT)]
    exchanges = [
        *org_exchanges(values),
        answer(issues_url(REPO), 403),
        answer(repo_url(REPO), 403),
        org_ok(),
        answer(repo_url(REPO), 403),
    ]
    built = git_run(tmp_path, exchanges, {git_url(name_of(REPO)): path})
    await built.store.sync(f"r{REPO}", git_url(name_of(REPO)), branches=["main"])
    at = replace(AT_THREADS, value=f"v3:git:{REPO}:{first}:{second}:0")
    batch = await built.connector.changes(built.source, at)
    assert [(change.kind, change.external_id) for change in batch.changes] == [
        ("deleted", f"{ITEM}/file/a.md"),
        ("added", f"repo/{NEXT}"),
    ]
    assert batch.changes[0].change_key.startswith("gh2:")
    assert batch.partial


# --- criterion 8: what is listed -------------------------------------------------------------


def added(external_id: str, path: str, kind: str = "added") -> Change:
    revision = None if kind == "deleted" else "state:1"
    return Change(kind, external_id, f"{external_id}:{kind}", path, revision)  # type: ignore[arg-type]


async def listed_rig(tmp_path: Path) -> GitRig:
    values = [record(1), off(12)]
    exchanges = [
        *org_exchanges(values),
        answer(repo_url(1), 403),
        org_ok(),
        answer(repo_url(1), 403),
    ]
    await repository(tmp_path / "1.git", [FILES])
    return git_run(tmp_path, exchanges, {git_url(name_of(1)): tmp_path / "1.git"})


@pytest.mark.parametrize("own", [True, False])
async def test_exactly_the_live_items_are_listed(tmp_path: Path, own: bool) -> None:
    built = await listed_rig(tmp_path)
    held = {f"repo/1/issue/{n}": f"stored/issues/{n}" for n in range(1, MAX_KNOWN_PAGE + 205)}
    held |= {"repo/1/file/a.md": "stored/a.md", "repo/1/tree": "stored/tree"}
    if own:
        held["repo/1"] = "stored"
    others = ["repo/12", "repo/12/file/a.md", "repo/10/tree", "repo/2/tree"]
    built.known.apply([added(i, path) for i, path in held.items()])
    built.known.apply([added(i, f"other/{n}") for n, i in enumerate(others)])
    dropped = "repo/1/issue/9999"
    built.known.apply([added(dropped, "gone"), added(dropped, "gone", "deleted")])
    if not own:
        built.known.apply([added("repo/1", "stored"), added("repo/1", "stored", "deleted")])
    found = await built.connector.discover(built.source)
    items = [item for item in found.items if item.collection_id == "repo/1"]
    assert len(items) == len(held)
    assert {item.ref.external_id: item.path for item in items} == held
    assert {(i.status, i.reason, i.source_revision) for i in items} == {
        ("skipped", "repository_denied", None)
    }
    assert {i.ref.external_id for i in found.items if i.collection_id == "repo/12"} == {
        "repo/12",
        "repo/12/tree",
    }
    assert found.partial
    built.transport.assert_all_used()  # and nothing else was asked


async def test_an_unavailable_view_fails_discover(tmp_path: Path) -> None:
    built = await listed_rig(tmp_path)
    with pytest.raises(KnownItemsUnavailable):
        await built.connector.discover(replace(built.source, known=KnownItems(built.source.id)))


@pytest.mark.parametrize("form", ["file/a.md", "commit/" + "c" * 40, "tree", "issue/5", "pull/5"])
async def test_no_evidence_without_a_revision(form: str) -> None:
    """The amendment of decision 3: what was not read again gets none, whatever the source
    answers by now. (The repository item: ``test_access_binding.py``.)"""
    built = run([])
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ItemRef(f"{ITEM}/{form}", "stored"))
    assert str(raised.value) == fail.NO_REVISION
    assert built.urls() == []


# --- criterion 9 -----------------------------------------------------------------------------


@pytest.mark.parametrize("readable", [False, True])
async def test_all_denied_raises(tmp_path: Path, readable: bool) -> None:
    """An unusable repository is not counted; a disabled one is, and is not denied."""
    values = [record(REPO), record(NEXT), record(1003, name="..")]
    values += [off(1004)] if readable else []
    exchanges = [*org_exchanges(values)]
    for number in (REPO, NEXT):
        exchanges += [answer(repo_url(number), 403, times=2), org_ok()]
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    if readable:
        assert (await built.connector.discover(built.source)).partial
        return
    with pytest.raises(ListingUnavailable) as raised:
        await built.connector.discover(built.source)
    assert raised.value.__context__ is None
    assert await built.mirror(REPO) is None


@pytest.mark.parametrize("method", METHODS)
async def test_403_on_every_request(tmp_path: Path, method: str) -> None:
    """A rate limit without headers, met after the inventory: never a denied repository."""
    everything = [record(REPO), record(NEXT)]
    exchanges = org_exchanges(everything)
    exchanges += [answer(repo_url(n), 403, times=9) for n in (REPO, NEXT)]
    exchanges += [answer(org_url(), 403, times=9)]
    built = git_run(tmp_path, exchanges, await remotes(tmp_path))
    with pytest.raises(ItemDenied):
        await call(built, method, None)


# --- criterion 10 ----------------------------------------------------------------------------


@pytest.mark.parametrize("all_denied", [False, True])
async def test_nothing_leaks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, all_denied: bool
) -> None:
    number = 987_654_321_012
    canary = "LEAK-CANARY-GH-NAME"
    values = [record(number, canary), *([] if all_denied else [off(NEXT)])]
    body = b'{"message": "LEAK-CANARY-GH-BODY"}'
    denied = answer(repo_url(number), 403, data=body, times=2)
    path = tmp_path / "remote.git"
    await repository(path, [FILES])
    exchanges = [*org_exchanges(values), denied, org_ok()]
    built = git_run(tmp_path, exchanges, {git_url(canary): path})
    built.known.apply([added(f"repo/{number}/issue/1", "LEAK-CANARY-GH-PATH")])
    texts: list[str] = []
    with caplog.at_level(logging.DEBUG):
        try:
            await built.connector.discover(built.source)
        except ListingUnavailable as error:
            assert all_denied
            texts += [str(error), repr(error), repr(error.args)]
    warnings = [r for r in caplog.records if r.getMessage() == "github repositories are denied"]
    assert [vars(r)["fields"] for r in warnings] == [
        {"source_id": str(built.source.id), "count": 1}
    ]
    texts += [repr(vars(r)) for r in caplog.records if r.name.startswith("brain")]
    texts += [repr(sync_errors.RepositoryDenied()), str(sync_errors.RepositoryDenied())]
    for text in texts:
        for secret in ("LEAK-CANARY", str(number), "synthetic-org"):
            assert secret not in text
