"""M05-4 criterion 4: ``discover`` of files and commits (decisions 6 and 9), and M05-10's
recovery from an unrelated history in ``discover`` (criteria 1 and 2). Synthetic repositories
through the real mirror store's local transport; the API replayed."""

from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import ApiUnavailable, MirrorMoved, RateLimited
from brain.connectors.github import git_path_policy as paths
from brain.core import git_object_policy
from brain.core.connector_api import (
    Discovery,
    FetchFailed,
    ItemDenied,
    ItemTooLarge,
    MirrorFailed,
    MirrorStore,
    ResponseTooLarge,
    SecretUnavailable,
)
from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport
from brain.testing.fake_git import AUTHOR, Commit, add_commits
from tests.connectors.github.git_support import (
    SyncRecorder,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.rest_support import GHES, NOW, Reads, answer
from tests.connectors.github.sync_support import (
    config,
    no_threads,
    ok,
    org_exchanges,
    record,
    repo_url,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
FILES = {b"README.md": b"# synthetic\n", b"src/a.py": b"a = 1\n"}


def left_out(found: Discovery) -> bool:
    """The gone repository has its collection and no item (M05-19 decision 3)."""
    return [c.external_id for c in found.collections] == ["repo/1001"] and not found.items


async def one(tmp_path: Path, files: dict[bytes, Any] | None = None, name: str = "r") -> Path:
    path = tmp_path / f"{name}.git"
    await repository(path, [FILES if files is None else files])
    return path


def remotes_of(tmp_path: Path, *ids: int) -> dict[str, Path]:
    return {git_url(name_of(n)): tmp_path / f"{n}.git" for n in ids}


async def test_items_and_collections(tmp_path: Path) -> None:
    await one(tmp_path, name="1001")
    await one(tmp_path, {b"other.md": b"other\n"}, name="1002")
    values = [record(1001), record(1002)]
    built = git_run(tmp_path, listing(*values), remotes_of(tmp_path, 1001, 1002))
    found = await built.connector.discover(built.source)
    ids = [item.ref.external_id for item in found.items]
    assert len(ids) == len(set(ids))
    assert {c.external_id for c in found.collections} == {"repo/1001", "repo/1002"}
    for repository_id in (1001, 1002):
        items = items_of(found, repository_id)
        assert {item.collection_id for item in items.values()} == {f"repo/{repository_id}"}
        assert any("/commit/" in key for key in items)
    assert set(items_of(found, 1001)) >= {"repo/1001/file/README.md", "repo/1001/file/src/a.py"}
    assert "repo/1002/file/other.md" in items_of(found, 1002)
    assert all(item.status == "available" for item in found.items)
    built.transport.assert_all_used()


@pytest.mark.parametrize(
    ("api_url", "web"),
    [("https://api.github.com", "https://github.com"), (GHES, "https://ghes.example.test")],
)
async def test_sync_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_url: str, web: str
) -> None:
    path = tmp_path / "r.git"
    await repository(path, [FILES], branch="trunk")
    value = record(1001, default_branch="trunk")
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    built = git_run(
        tmp_path,
        listing(value, api=api_url),
        {git_url(name_of(1001), web): path},
        settings=config(api_url=api_url),
    )
    found = items_of(await built.connector.discover(built.source), 1001)
    assert "repo/1001/file/README.md" in found
    ((key, url, branches, credential),) = recorder.calls
    assert (key, url, branches) == ("r1001", f"{web}/synthetic-org/{name_of(1001)}.git", ("trunk",))
    assert credential is not None
    assert credential.origin == web
    assert recorder.related == [True]
    built.transport.assert_all_used()


class FailingCheck(ReplayTransport):
    """Replays, but the post-sync ``GET /repositories/1001`` raises ``error``."""

    def __init__(self, exchanges: list[Exchange], error: BaseException) -> None:
        super().__init__(exchanges)
        self.error = error

    async def send(self, hop: Hop) -> Replayed:
        if hop.url.text == repo_url(1001):
            self.asked.append(hop)
            raise self.error
        return await super().send(hop)


def _limited() -> Exchange:
    reset = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + 3600))))
    return answer(repo_url(1001), 403, reset)


CHECKS: dict[str, Any] = {
    "name": [ok(repo_url(1001), record(1001, "synthetic-renamed"))],
    "login": [ok(repo_url(1001), record(1001, owner="synthetic-org-2"))],
    "owner-id": [ok(repo_url(1001), record(1001, owner_id=501))],
    "404": [answer(repo_url(1001), 404)],
    "403": [answer(repo_url(1001), 403)],
    "timeout": FetchFailed("timeout"),
    "500": [answer(repo_url(1001), 500, times=3)],
    "rate-limit": [_limited()],
}


RAISED: dict[str, type[Exception]] = {
    "name": MirrorMoved,
    "login": MirrorMoved,
    "owner-id": MirrorMoved,
    "403": ItemDenied,
    "timeout": FetchFailed,
    "500": ApiUnavailable,
    "rate-limit": RateLimited,
}


@pytest.mark.parametrize("case", list(CHECKS))
async def test_post_sync_check(tmp_path: Path, case: str) -> None:
    await one(tmp_path, name="1001")
    value = record(1001)
    check = CHECKS[case]
    if isinstance(check, BaseException):
        transport: ReplayTransport = FailingCheck(org_exchanges([value]), check)
    else:
        transport = ReplayTransport([*org_exchanges([value]), *check])
    built = git_run(tmp_path, transport, remotes_of(tmp_path, 1001))
    if case == "404":
        assert left_out(await built.connector.discover(built.source))
    else:
        with pytest.raises(Exception) as raised:  # noqa: PT011 - the class is checked below
            await built.connector.discover(built.source)
        assert type(raised.value) is RAISED[case]
        assert not isinstance(raised.value, ItemTooLarge)
    assert await built.mirror(1001) is None
    assert transport.urls_asked().count(repo_url(1001)) >= 1


async def _raise_on_sync(error: BaseException) -> Any:
    async def before(_store: MirrorStore, _key: str) -> None:
        raise error

    return before


@pytest.mark.parametrize("case", ["git", "too-large", "cancelled"])
async def test_sync_failure_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    await one(tmp_path, name="1001")
    value = record(1001)
    source_id = uuid4()
    first = git_run(tmp_path, listing(value), remotes_of(tmp_path, 1001), source_id=source_id)
    await first.connector.discover(first.source)
    assert await first.mirror(1001) is not None
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    exchanges = [*org_exchanges([value]), *no_threads(value)]
    if case == "git":
        recorder.after = await _raise_on_sync(MirrorFailed("git"))
    elif case == "too-large":
        recorder.after = await _raise_on_sync(ResponseTooLarge())
    if case == "cancelled":
        transport: ReplayTransport = FailingCheck(exchanges, asyncio.CancelledError())
    else:
        transport = ReplayTransport(exchanges)
    built = git_run(tmp_path, transport, remotes_of(tmp_path, 1001), source_id=source_id)
    if case == "too-large":
        found = items_of(await built.connector.discover(built.source), 1001)
        assert list(found) == ["repo/1001/tree"]
        assert found["repo/1001/tree"].reason == "too_large"
    else:
        expected: type[BaseException] = MirrorFailed if case == "git" else asyncio.CancelledError
        with pytest.raises(expected):
            await built.connector.discover(built.source)
    assert await built.mirror(1001) is None


async def test_refused_branch_keeps_mirror(tmp_path: Path) -> None:
    await one(tmp_path, name="1001")
    source_id = uuid4()
    first = git_run(
        tmp_path, listing(record(1001)), remotes_of(tmp_path, 1001), source_id=source_id
    )
    await first.connector.discover(first.source)
    refused = record(1001, default_branch="bad..branch")
    built = git_run(
        tmp_path,
        [*org_exchanges([refused]), *no_threads(refused)],
        remotes_of(tmp_path, 1001),
        source_id=source_id,
    )
    found = items_of(await built.connector.discover(built.source), 1001)
    assert {key: item.reason for key, item in found.items()} == {
        "repo/1001/tree": "branch_unusable"
    }
    assert await built.mirror(1001) is not None


async def test_listing_uses_own_heads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await one(tmp_path, name="1001")
    foreign = {path: b"FOREIGN " + content for path, content in FILES.items()}
    await one(tmp_path, foreign, name="foreign")
    foreign_url = "https://github.com/synthetic-org/synthetic-foreign.git"
    remotes = {**remotes_of(tmp_path, 1001), foreign_url: tmp_path / "foreign.git"}
    recorder = SyncRecorder()

    async def after(store: MirrorStore, key: str) -> None:
        recorder.after = None  # once
        await store.sync(key, foreign_url, branches=["main"], require_related=False)

    recorder.after = after
    recorder.install(monkeypatch)
    built = git_run(tmp_path, listing(record(1001)), remotes)
    found = items_of(await built.connector.discover(built.source), 1001)
    revisions = {item.ref.source_revision for item in found.values()}
    for path, content in FILES.items():
        own = "git:" + paths.blob_id(content, 40)
        assert found[paths.file_id(1001, path)].ref.source_revision == own
        assert "git:" + paths.blob_id(foreign[path], 40) not in revisions
    assert len(recorder.calls) == 2  # this call's sync, then the concurrent one


def _bad_commit(tmp_path: Path) -> Any:
    raw = (
        b"tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\n"
        + b"author " + AUTHOR + b" notadate +0000\n"
        + b"committer " + AUTHOR + b" 1700000000 +0000\n\nbad\n"
    )  # fmt: skip
    return Commit(raw=raw)


MARKERS: dict[str, tuple[str, dict[str, Any]]] = {
    "disabled": ("disabled", {"disabled": True}),
    "missing-branch": ("branch_unusable", {"default_branch": None}),
    "branch-not-str": ("branch_unusable", {"default_branch": 7}),
    "refused-branch": ("branch_unusable", {"default_branch": "bad..branch"}),
    "dash-name": ("name_unusable", {"name": "-synthetic"}),
    "too-large": ("too_large", {}),
    "too-many": ("too_many", {}),
    "integrity": ("integrity", {}),
}


@pytest.mark.parametrize("case", list(MARKERS))
async def test_marker_reasons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    reason, changes = MARKERS[case]
    path = tmp_path / "1001.git"
    if case == "too-large":
        await repository(path, [{b"big.bin": random.Random(1).randbytes(1_300_000)}])
    elif case == "integrity":
        await repository(path, [_bad_commit(tmp_path)])
    else:
        await repository(path, [FILES])
    if case == "too-many":
        monkeypatch.setattr(git_object_policy, "MAX_TREE_ENTRIES", 1)
    value = record(1001) | changes
    exchanges = [*org_exchanges([value]), *no_threads(value)]
    if case == "too-many":
        exchanges.append(ok(repo_url(1001), value))
    remotes = {git_url(name_of(1001)): path}
    store: dict[str, Any] = {"git_max_mirror_bytes": 1024**2} if case == "too-large" else {}
    built = git_run(tmp_path, exchanges, remotes, **store)
    found = await built.connector.discover(built.source)
    items = items_of(found, 1001)
    assert list(items) == ["repo/1001/tree"]
    marker = items["repo/1001/tree"]
    assert (marker.status, marker.reason) == ("skipped", reason)
    assert marker.collection_id == "repo/1001"
    assert marker.ref.source_revision is not None
    assert marker.ref.source_revision.startswith("state:")
    built.transport.assert_all_used()
    if case in ("too-large", "integrity"):
        assert await built.mirror(1001) is None


ERRORS: dict[str, BaseException] = {
    **{reason: MirrorFailed(reason) for reason in ("git", "denied", "not_found", "busy")},
    "unavailable": MirrorFailed("unavailable"),
    "storage": MirrorFailed("storage"),
    "timeout": FetchFailed("timeout"),
}


@pytest.mark.parametrize("case", [*ERRORS, "token-missing"])
async def test_errors_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    await one(tmp_path, name="1001")
    value = record(1001)
    reads = Reads()
    if case == "token-missing":
        reads = Reads(token=None)
    else:
        recorder = SyncRecorder()
        recorder.before = await _raise_on_sync(ERRORS[case])
        recorder.install(monkeypatch)
    built = git_run(tmp_path, org_exchanges([value]), remotes_of(tmp_path, 1001), reads=reads)
    expected = SecretUnavailable if case == "token-missing" else type(ERRORS[case])
    with pytest.raises(expected) as raised:
        await built.connector.discover(built.source)
    if isinstance(raised.value, MirrorFailed):
        assert raised.value.reason == case
    assert not isinstance(raised.value, ItemTooLarge)
    assert await built.mirror(1001) is None


async def test_empty_repository(tmp_path: Path) -> None:
    await repository(tmp_path / "1001.git", [])
    built = git_run(tmp_path, listing(record(1001)), remotes_of(tmp_path, 1001))
    found = await built.connector.discover(built.source)
    assert items_of(found, 1001) == {}
    assert [item.ref.external_id for item in found.items] == ["repo/1001"]


async def test_no_name_chooses_key(tmp_path: Path) -> None:
    await one(tmp_path, {b"one.md": b"repository one\n"}, name="one")
    await one(tmp_path, {b"two.md": b"repository two\n"}, name="two")
    source_id = uuid4()
    url_a, url_b = git_url("synthetic-a"), git_url("synthetic-b")
    first_values = [record(1001, "synthetic-a"), record(1002, "synthetic-b")]
    first = git_run(
        tmp_path,
        listing(*first_values),
        {url_a: tmp_path / "one.git", url_b: tmp_path / "two.git"},
        source_id=source_id,
    )
    before = await first.connector.discover(first.source)
    swapped = [record(1001, "synthetic-b"), record(1002, "synthetic-a")]
    second = git_run(
        tmp_path,
        listing(*swapped),
        {url_b: tmp_path / "one.git", url_a: tmp_path / "two.git"},
        source_id=source_id,
    )
    after = await second.connector.discover(second.source)
    for repository_id in (1001, 1002):
        old = {k: v.ref.source_revision for k, v in items_of(before, repository_id).items()}
        new = {k: v.ref.source_revision for k, v in items_of(after, repository_id).items()}
        assert old == new
    assert "repo/1001/file/one.md" in items_of(after, 1001)
    assert "repo/1002/file/two.md" in items_of(after, 1002)
    for repository_id, path, content in ((1001, b"one.md", b"repository one\n"),
                                         (1002, b"two.md", b"repository two\n")):  # fmt: skip
        mirror = await second.mirror(repository_id)
        assert mirror is not None
        head = await mirror.head("main")
        assert head is not None
        assert await mirror.read_path(head, path, max_bytes=1024) == content


async def _unrelated(tmp_path: Path) -> tuple[Any, str]:
    """``r1001`` synced from ``1001.git``, whose ``main`` then moves to an orphan history; the
    source id and the new head."""
    path = await one(tmp_path, name="1001")
    source_id = uuid4()
    first = git_run(
        tmp_path, listing(record(1001)), remotes_of(tmp_path, 1001), source_id=source_id
    )
    await first.connector.discover(first.source)
    (new,) = await add_commits(path, [Commit({b"other.md": b"unrelated\n"}, orphan=True)])
    return source_id, new


def _unrelated_check(case: str) -> Any:
    """The post-sync check of each case, built afresh (a replayed exchange is used up)."""
    if case == "name":
        return [ok(repo_url(1001), record(1001, "synthetic-renamed"))]
    if case == "404":
        return [answer(repo_url(1001), 404)]
    return FetchFailed("timeout") if case == "timeout" else None


@pytest.mark.parametrize("case", ["name", "404", "timeout", "cancelled"])
async def test_unrelated_then_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    source_id, _new = await _unrelated(tmp_path)
    value = record(1001)
    check = _unrelated_check(case)
    recorder = SyncRecorder()
    exchanges = [*org_exchanges([value]), *no_threads(value)]  # threads, were the check skipped
    if isinstance(check, BaseException):
        transport: ReplayTransport = FailingCheck(exchanges, check)
    elif check is None:  # cancelled during the fresh sync

        async def before(_store: MirrorStore, _key: str) -> None:
            if len(recorder.calls) == 2:
                raise asyncio.CancelledError()

        recorder.before = before
        transport = ReplayTransport(exchanges)
    else:
        transport = ReplayTransport([*exchanges, *check])
    recorder.install(monkeypatch)
    built = git_run(tmp_path, transport, remotes_of(tmp_path, 1001), source_id=source_id)
    if case == "404":
        assert left_out(await built.connector.discover(built.source))
    else:
        expected: type[BaseException] = asyncio.CancelledError if check is None else RAISED[case]
        with pytest.raises(expected):
            await built.connector.discover(built.source)
    assert recorder.related == [True, True]  # the refused sync, then the fresh one
    assert await built.mirror(1001) is None
    asked = transport.urls_asked().count(repo_url(1001))
    if check is None:
        assert asked == 0  # cancelled before any check
    else:
        assert asked >= 1  # the check follows the fresh sync


async def test_unrelated_discover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id, new = await _unrelated(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    built = git_run(
        tmp_path, listing(record(1001)), remotes_of(tmp_path, 1001), source_id=source_id
    )
    found = items_of(await built.connector.discover(built.source), 1001)
    assert {key: item.ref.source_revision for key, item in found.items()} == {
        "repo/1001/file/other.md": "git:" + paths.blob_id(b"unrelated\n", 40),
        f"repo/1001/commit/{new}": f"git:{new}",
    }
    assert recorder.related == [True, True]
    built.transport.assert_all_used()


async def test_unrelated_remove_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id, _new = await _unrelated(tmp_path)

    async def remove(_store: MirrorStore, _key: str) -> None:
        raise MirrorFailed("busy")

    monkeypatch.setattr(MirrorStore, "remove", remove)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    value = record(1001)
    built = git_run(
        tmp_path, org_exchanges([value]), remotes_of(tmp_path, 1001), source_id=source_id
    )
    with pytest.raises(MirrorFailed) as raised:
        await built.connector.discover(built.source)
    assert raised.value.reason == "busy"
    assert raised.value.__cause__ is None
    assert len(recorder.calls) == 1  # no second sync
    assert repo_url(1001) not in built.urls()
