"""M05-4 criterion 5: ``changes`` with Git parts and the ``v3`` checkpoint grammar (decision 8),
and M05-10 criteria 1 and 2: every sync requires a related history, and the recovery from an
unrelated one.

Synthetic repositories through the real mirror store's local transport; the API replayed.
"""

from __future__ import annotations

import random
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.connectors.github import (
    CHANGES_PER_BATCH,
    SYNCS_PER_BATCH,
    changes_pass,
    git_items,
    mirror_sync,
    pass_policy,
)
from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.git_auth import (
    GitCredentials,
    GitCredentialsFactory,
    TokenGitCredentials,
)
from brain.connectors.github.pass_policy import MAX_DECIMAL
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    Credential,
    ItemGone,
    MirrorFailed,
    MirrorStore,
    PermissionUnknown,
    Registry,
    Source,
)
from brain.testing import connector_contract_values as kit
from brain.testing.fake_fetch import Exchange
from brain.testing.fake_git import Commit, Executable, Symlink, add_commits
from tests.connectors.github.git_support import (
    GitRig,
    SyncRecorder,
    checks,
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    off,
    repository,
    served,
)
from tests.connectors.github.rest_support import ok
from tests.connectors.github.sync_support import (
    link,
    no_threads,
    org_object,
    org_url,
    record,
    repo_url,
    repos_url,
)
from tests.connectors.github.thread_support import issue, pull, threads

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]


def _bare(path: Path, *args: str) -> str:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(path), "GIT_CONFIG_NOSYSTEM": "1"}
    command = ["/usr/bin/git", f"--git-dir={path}", *args]
    done = subprocess.run(command, env=env, capture_output=True, check=True)
    return done.stdout.decode().strip()


def rig(
    tmp_path: Path,
    values: list[dict[str, Any]],
    source_id: UUID,
    remotes: dict[str, Path] | None = None,
) -> GitRig:
    if remotes is None:
        remotes = {git_url(name_of(v["id"])): tmp_path / f"{v['id']}.git" for v in values}
    return git_run(tmp_path, served(*values), remotes, source_id=source_id)


def flat(batches: list[ChangeBatch]) -> list[Change]:
    return [change for batch in batches for change in batch.changes]


def summary(changes: list[Change]) -> list[tuple[str, str]]:
    return [(change.kind, change.external_id) for change in changes]


def fid(repository_id: int, path: bytes) -> str:
    return paths.file_id(repository_id, path)


async def test_first_pass_adds_everything(tmp_path: Path) -> None:
    shas = await repository(tmp_path / "1001.git", [{b"a.md": b"a\n"}, {b"b.md": b"b\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    synced, batch = await drain(built.connector, built.source)
    # M05-11: the batch that synced ends there, and the next one lists from :0
    assert summary(list(synced.changes)) == [("added", "repo/1001")]
    assert synced.next_checkpoint == Checkpoint(f"v3:git:1001:-:{shas[1]}:0")
    assert not synced.complete
    assert batch.complete
    assert batch.next_checkpoint == Checkpoint("v3:start")
    assert summary([*synced.changes, *batch.changes]) == [
        ("added", "repo/1001"),
        ("added", fid(1001, b"a.md")),
        ("added", fid(1001, b"b.md")),
        ("added", f"repo/1001/commit/{shas[0]}"),
        ("added", f"repo/1001/commit/{shas[1]}"),
    ]
    for change in batch.changes:
        assert change.collection_id == "repo/1001"
    file = batch.changes[0]
    assert file.source_revision == "git:" + paths.blob_id(b"a\n", 40)
    assert file.path is not None
    assert file.title == "a.md"


async def test_diff(tmp_path: Path) -> None:
    path = tmp_path / "1001.git"
    renamed = b"renamed content, long enough to be found as a rename\n" * 4
    await repository(
        path,
        [
            {
                b"a.md": b"a\n",
                b"b.md": b"b\n",
                b"c.md": b"c\n",
                b"d.md": b"d\n",
                b"link": Symlink(b"a.md"),
                b"mode.sh": b"echo synthetic\n",
                b"old.md": renamed,
            }
        ],
    )
    source_id = uuid4()
    built = rig(tmp_path, [record(1001)], source_id)
    await drain(built.connector, built.source)
    (head,) = await add_commits(
        path,
        [
            {
                b"a.md": b"a changed\n",
                b"b.md": None,
                b"d.md": Symlink(b"a.md"),
                b"e.md": b"e\n",
                b"link": b"now a file\n",
                b"mode.sh": Executable(b"echo synthetic\n"),
                b"new.md": renamed,
                b"old.md": None,
            }
        ],
    )
    changes = flat(await drain(built.connector, built.source))
    assert summary(changes) == [
        ("added", "repo/1001"),
        ("added", fid(1001, b"a.md")),
        ("deleted", fid(1001, b"b.md")),
        ("deleted", fid(1001, b"d.md")),
        ("added", fid(1001, b"e.md")),
        ("added", fid(1001, b"link")),
        ("added", fid(1001, b"mode.sh")),
        ("added", fid(1001, b"new.md")),
        ("deleted", fid(1001, b"old.md")),
        ("added", f"repo/1001/commit/{head}"),
    ]
    for change in changes:
        if change.kind == "deleted":
            assert (change.path, change.source_revision, change.title) == (None, None, None)


async def test_force_push_related(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "1001.git"
    base, old = await repository(path, [{b"keep.md": b"k\n"}, {b"gone.md": b"g\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    _bare(path, "update-ref", "refs/heads/main", base)  # rewrite the last commit
    (new,) = await add_commits(path, [{b"fresh.md": b"f\n"}])
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    assert summary(flat(await drain(built.connector, built.source))) == [
        ("added", "repo/1001"),
        ("added", fid(1001, b"fresh.md")),
        ("deleted", fid(1001, b"gone.md")),
        ("added", f"repo/1001/commit/{base}"),  # old is not on new's chain: the whole window
        ("added", f"repo/1001/commit/{new}"),
    ]
    assert recorder.keys() == ["r1001"]
    assert recorder.related == [True]
    mirror = await built.mirror(1001)
    assert mirror is not None
    assert await mirror.has_commit(old)  # a related history is installed over the old one


class CountingCredentials:
    """Counts ``credential()`` calls of the token provider it wraps."""

    def __init__(self, inner: GitCredentials) -> None:
        self.inner = inner
        self.calls = 0

    async def credential(self) -> Credential:
        self.calls += 1
        return await self.inner.credential()


def _counting(counted: list[CountingCredentials]) -> GitCredentialsFactory:
    def build(source: Source, settings: SyncSettings) -> GitCredentials:
        provider = CountingCredentials(TokenGitCredentials(source, settings.web_origin))
        counted.append(provider)
        return provider

    return build


def _events(monkeypatch: pytest.MonkeyPatch, recorder: SyncRecorder) -> list[str]:
    """``sync`` and ``remove`` in the order they ran (the recorder installed)."""
    events: list[str] = []
    original = MirrorStore.remove

    async def remove(store: MirrorStore, key: str) -> None:
        events.append(f"remove {key}")
        await original(store, key)

    async def before(_store: MirrorStore, key: str) -> None:
        events.append(f"sync {key}")

    monkeypatch.setattr(MirrorStore, "remove", remove)
    recorder.before = before
    recorder.install(monkeypatch)
    return events


async def _orphaned(path: Path, files: dict[bytes, bytes]) -> str:
    (new,) = await add_commits(path, [Commit(files, orphan=True)])
    return new


def count_syncs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The key of each ``mirror_sync.sync_checked`` call (one checked sync each), in order."""
    checked: list[str] = []
    original = mirror_sync.sync_checked

    async def spy(*args: Any) -> Any:
        checked.append(args[2].key)
        return await original(*args)

    monkeypatch.setattr(git_items, "sync_checked", spy)
    return checked


async def test_unrelated_history_resynced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "1001.git"
    old = await repository(path, [{b"keep.md": b"k\n", b"gone.md": b"g\n"}])
    source_id = uuid4()
    built = rig(tmp_path, [record(1001)], source_id)
    await drain(built.connector, built.source)
    new = await _orphaned(path, {b"keep.md": b"k\n", b"fresh.md": b"f\n"})
    counted: list[CountingCredentials] = []
    remotes = {git_url(name_of(1001)): path}
    again = git_run(
        tmp_path,
        served(record(1001)),
        remotes,
        source_id=source_id,
        git_credentials=_counting(counted),
    )
    recorder = SyncRecorder()
    events = _events(monkeypatch, recorder)
    changes = flat(await drain(again.connector, again.source))
    assert summary(changes) == [
        ("added", "repo/1001"),
        ("added", fid(1001, b"fresh.md")),
        ("added", fid(1001, b"keep.md")),
        ("added", f"repo/1001/commit/{new}"),
    ]
    assert fid(1001, b"gone.md") not in {change.external_id for change in changes}
    mirror = await again.mirror(1001)
    assert mirror is not None
    assert not await mirror.has_commit(old[-1])
    assert await mirror.head("main") == new
    assert events == ["sync r1001", "remove r1001", "sync r1001"]
    assert recorder.related == [True, True]
    assert [call[0] for call in recorder.calls] == ["r1001", "r1001"]
    assert [provider.calls for provider in counted] == [1, 0]  # M05-11: the list needs none
    assert recorder.calls[0][3] is recorder.calls[1][3]  # the same credential, asked once


async def test_unrelated_resume_in_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "1001.git"
    await repository(path, [{b"keep.md": b"k\n", b"gone.md": b"g\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    new = await _orphaned(path, {b"a.md": b"a\n", b"b.md": b"b\n", b"c.md": b"c\n"})
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 3)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    first = await built.connector.changes(built.source, None)
    assert not first.complete
    assert first.next_checkpoint == Checkpoint(f"v3:git:1001:-:{new}:0")  # M05-11: ends at sync
    assert len(recorder.calls) == 2  # the refused sync and the fresh one
    rest = await drain(built.connector, built.source, first.next_checkpoint.value)
    assert rest[0].next_checkpoint == Checkpoint(f"v3:git:1001:-:{new}:3")
    assert len(recorder.calls) == 2  # the resume reads the list again without a sync
    assert summary([*first.changes, *flat(rest)]) == [
        ("added", "repo/1001"),
        ("added", fid(1001, b"a.md")),
        ("added", fid(1001, b"b.md")),
        ("added", fid(1001, b"c.md")),
        ("added", f"repo/1001/commit/{new}"),
    ]
    assert rest[-1].complete


async def test_unrelated_counts_one_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = (1001, 1002, 1003)
    for n in ids:
        await repository(tmp_path / f"{n}.git", [{f"{n}.md".encode(): b"synthetic\n"}])
    built = rig(tmp_path, [record(n) for n in ids], uuid4())
    await drain(built.connector, built.source)
    new = await _orphaned(tmp_path / "1001.git", {b"fresh.md": b"f\n"})
    monkeypatch.setattr(changes_pass, "SYNCS_PER_BATCH", 2)
    checked = count_syncs(monkeypatch)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    batch = await built.connector.changes(built.source, None)
    assert not batch.complete
    # M05-11: the batch ends after its one checked sync (a refusal, remove and a fresh sync)
    assert checked == ["r1001"]
    assert recorder.keys() == ["r1001", "r1001"]
    assert batch.next_checkpoint == Checkpoint(f"v3:git:1001:-:{new}:0")
    assert summary(list(batch.changes)) == [("added", "repo/1001")]
    rest = await drain(built.connector, built.source, batch.next_checkpoint.value)
    assert checked == ["r1001", "r1002", "r1003"]
    assert summary(flat(rest)) == [
        ("added", fid(1001, b"fresh.md")),
        ("added", f"repo/1001/commit/{new}"),
        ("added", "repo/1002"),
        ("added", "repo/1003"),
    ]


async def test_second_unrelated_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "1001.git"
    await repository(path, [{b"keep.md": b"k\n"}])
    await repository(tmp_path / "third.git", [{b"third.md": b"third\n"}])
    third_url = git_url("synthetic-third")
    remotes = {git_url(name_of(1001)): path, third_url: tmp_path / "third.git"}
    built = rig(tmp_path, [record(1001)], uuid4(), remotes)
    await drain(built.connector, built.source)
    await _orphaned(path, {b"fresh.md": b"f\n"})
    recorder = SyncRecorder()
    seen: list[str] = []

    async def before(store: MirrorStore, key: str) -> None:
        seen.append(key)
        if len(seen) == 2:  # the fresh sync only: a concurrent sync installs a third history
            recorder.before = None
            await store.sync(key, third_url, branches=["main"], require_related=False)

    recorder.before = before
    recorder.install(monkeypatch)
    with pytest.raises(MirrorFailed) as raised:
        await built.connector.changes(built.source, None)
    assert raised.value.reason == "unrelated"
    assert await built.mirror(1001) is None
    own = git_url(name_of(1001))
    # the refused sync, the fresh sync (recorded before its hook runs), and the hook's own sync
    assert [call[1] for call in recorder.calls] == [own, own, third_url]
    assert recorder.related == [True, True, False]


async def test_every_sync_requires_related(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for n in (1001, 1002, 1003):
        await repository(tmp_path / f"{n}.git", [{b"a.md": f"{n}\n".encode()}])
    source_id = uuid4()
    first = rig(tmp_path, [record(1001), record(1002)], source_id)
    await drain(first.connector, first.source)
    await add_commits(tmp_path / "1001.git", [{b"b.md": b"changed\n"}])
    built = rig(tmp_path, [record(n) for n in (1001, 1002, 1003)], source_id)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    await drain(built.connector, built.source)  # changed, unchanged, first sync
    await built.connector.discover(built.source)
    assert recorder.keys() == ["r1001", "r1002", "r1003"] * 2
    assert recorder.related == [True] * 6


async def test_branch_deleted_on_remote(tmp_path: Path) -> None:
    path = tmp_path / "1001.git"
    await repository(path, [{b"a.md": b"a\n", b"b.md": b"b\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    _bare(path, "update-ref", "-d", "refs/heads/main")
    assert summary(flat(await drain(built.connector, built.source))) == [
        ("added", "repo/1001"),
        ("deleted", fid(1001, b"a.md")),
        ("deleted", fid(1001, b"b.md")),
    ]


async def test_default_branch_switched(tmp_path: Path) -> None:
    path = tmp_path / "1001.git"
    await repository(path, [{b"a.md": b"a\n", b"only-main.md": b"m\n"}])
    (dev,) = await add_commits(
        path, [Commit({b"a.md": b"a\n", b"dev.md": b"d\n"}, orphan=True)], branch="dev"
    )
    source_id = uuid4()
    built = rig(tmp_path, [record(1001)], source_id)
    await drain(built.connector, built.source)
    switched = rig(tmp_path, [record(1001, default_branch="dev")], source_id)
    assert summary(flat(await drain(switched.connector, switched.source)))[1:] == [
        ("added", fid(1001, b"a.md")),
        ("added", fid(1001, b"dev.md")),
        ("added", f"repo/1001/commit/{dev}"),
    ]
    found = await switched.connector.discover(switched.source)
    listed = {item.ref.external_id for item in found.items}
    assert fid(1001, b"only-main.md") not in listed  # reconcile deletes it
    assert fid(1001, b"dev.md") in listed


async def test_resume_in_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = {f"f{n:04d}.txt".encode(): f"{n}\n".encode() for n in range(1201)}
    (head,) = await repository(tmp_path / "1001.git", [files])
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    built = rig(tmp_path, [record(1001)], uuid4())
    batches = await drain(built.connector, built.source)
    assert [len(batch.changes) for batch in batches] == [1, 500, 500, 202]
    assert [batch.complete for batch in batches] == [False, False, False, True]
    assert [batch.next_checkpoint.value for batch in batches] == [
        f"v3:git:1001:-:{head}:0",
        f"v3:git:1001:-:{head}:500",
        f"v3:git:1001:-:{head}:1000",
        "v3:start",
    ]
    assert recorder.keys() == ["r1001"]
    changes = flat(batches)
    assert summary(changes)[0] == ("added", "repo/1001")
    assert [c.external_id for c in changes[1:1202]] == [fid(1001, p) for p in sorted(files)]
    assert changes[-1].external_id == f"repo/1001/commit/{head}"


async def test_resume_deleted_branch(tmp_path: Path) -> None:
    path = tmp_path / "1001.git"
    files = {f"f{n:03d}.txt".encode(): f"{n}\n".encode() for n in range(700)}
    (old,) = await repository(path, [files])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    _bare(path, "update-ref", "-d", "refs/heads/main")
    batches = await drain(built.connector, built.source)
    assert [batch.next_checkpoint.value for batch in batches] == [
        f"v3:git:1001:{old}:-:0",
        f"v3:git:1001:{old}:-:500",
        "v3:start",
    ]
    deleted = [c.external_id for c in flat(batches) if c.kind == "deleted"]
    assert sorted(deleted) == sorted(fid(1001, p) for p in files)
    assert len(deleted) == len(set(deleted)) == 700


async def test_sync_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``SYNCS_PER_BATCH`` stays a bound (M05-11 decision 1): without room for a sync the batch
    ends before it, at the last reported position."""
    await repository(tmp_path / "1001.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    assert SYNCS_PER_BATCH == 50
    monkeypatch.setattr(changes_pass, "SYNCS_PER_BATCH", 0)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    first = await built.connector.changes(built.source, None)
    assert not first.complete
    assert first.next_checkpoint == Checkpoint("v3:repo:1001")
    assert summary(list(first.changes)) == [("added", "repo/1001")]
    assert recorder.calls == []


async def test_no_sync_on_full_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "1000.git"
    await repository(path, [{b"a.md": b"a\n", b"gone.md": b"g\n"}])
    source_id = uuid4()
    synced = rig(tmp_path, [record(1000)], source_id)
    await drain(synced.connector, synced.source)
    (head,) = await add_commits(path, [{b"gone.md": None}])
    values = [*(off(n) for n in range(1, 500)), record(1000)]
    built = rig(tmp_path, values, source_id, {git_url(name_of(1000)): path})
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    first = await built.connector.changes(built.source, None)
    assert len(first.changes) == CHANGES_PER_BATCH
    assert first.changes[-1].external_id == "repo/1000"
    assert first.next_checkpoint == Checkpoint("v3:repo:1000")
    assert not first.complete
    assert recorder.keys() == []
    second = await built.connector.changes(built.source, first.next_checkpoint)
    assert recorder.keys() == ["r1000"]
    assert list(second.changes) == []  # M05-11: the batch that synced ends there
    third = await built.connector.changes(built.source, second.next_checkpoint)
    assert recorder.keys() == ["r1000"]
    assert summary(list(third.changes)) == [
        ("deleted", fid(1000, b"gone.md")),
        ("added", f"repo/1000/commit/{head}"),
    ]
    assert third.complete


@pytest.mark.parametrize("case", ["left", "disabled", "dash-name"])
async def test_resume_repository_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    (seven,) = await repository(tmp_path / "7.git", [{b"seven.md": b"7\n"}])
    await repository(tmp_path / "8.git", [{b"eight.md": b"8\n"}])
    source_id = uuid4()
    both = rig(tmp_path, [record(7), record(8)], source_id)
    await drain(both.connector, both.source)
    await add_commits(tmp_path / "7.git", [{b"seven.md": b"changed\n"}])
    values = {
        "left": [record(8)],
        "disabled": [off(7), record(8)],
        "dash-name": [record(7, "-synthetic"), record(8)],
    }[case]
    remotes = {git_url(name_of(8)): tmp_path / "8.git", git_url(name_of(7)): tmp_path / "7.git"}
    built = rig(tmp_path, values, source_id, remotes)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    checkpoint = f"v3:git:7:-:{seven}:1"  # a list with entries left to report
    changes = flat(await drain(built.connector, built.source, checkpoint))
    assert all(not change.external_id.startswith("repo/7") for change in changes)
    assert summary(changes) == [("added", "repo/8")]
    assert [call[0] for call in recorder.calls] == ["r8"]  # r7 is never synced


async def test_resume_after_lost_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = await repository(tmp_path / "1001.git", [{b"a.md": b"a\n"}, {b"b.md": b"b\n"}])
    source_id = uuid4()
    built = rig(tmp_path, [record(1001)], source_id)
    await drain(built.connector, built.source)
    await built.store.remove("r1001")
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    # the Git part is over for this pass (M05-19 decision 4)
    (rest,) = await drain(built.connector, built.source, f"v3:git:1001:{old}:{new}:1")
    assert not rest.changes
    assert recorder.keys() == []
    batches = await drain(built.connector, built.source)  # the next pass
    assert recorder.keys() == ["r1001"]
    assert batches[0].next_checkpoint == Checkpoint(f"v3:git:1001:-:{new}:0")
    assert summary(flat(batches)) == [
        ("added", "repo/1001"),
        ("added", fid(1001, b"a.md")),
        ("added", fid(1001, b"b.md")),
        ("added", f"repo/1001/commit/{old}"),
        ("added", f"repo/1001/commit/{new}"),
    ]


@pytest.mark.parametrize(
    "value",
    [
        "v1:after:1001",
        "v2:after:1001:0",
        "v2:after:1001:3",
        "v1:start",
        "v2:start",
        "v3:thread:1001:5",
    ],
)
async def test_earlier_checkpoints_never_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    path = tmp_path / "1001.git"
    await repository(path, [{b"a.md": b"a\n", b"gone.md": b"g\n"}])
    await repository(tmp_path / "1002.git", [{b"z.md": b"z\n"}])
    source_id = uuid4()
    built = rig(tmp_path, [record(1001), record(1002)], source_id)
    await drain(built.connector, built.source)
    (head,) = await add_commits(path, [{b"gone.md": None}])
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    got = summary(flat(await drain(built.connector, built.source, value)))
    git_part = [("deleted", fid(1001, b"gone.md")), ("added", f"repo/1001/commit/{head}")]
    if value.startswith(("v1:after", "v2:after")):
        assert got == [*git_part, ("added", "repo/1002")]
        assert recorder.keys() == ["r1001", "r1002"]
    elif value.endswith(":start"):
        assert got == [("added", "repo/1001"), *git_part, ("added", "repo/1002")]
    else:  # no thread part before M05-8's code: the repository is done
        assert got == [("added", "repo/1002")]
        assert recorder.keys() == ["r1002"]


@pytest.mark.parametrize("limit", [1, 2, 3])
async def test_order_within_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    files = [{b"a.md": b"a\n", b"b.md": b"b\n"}, {b"c.md": b"c\n"}]
    shas = await repository(tmp_path / "1001.git", files)
    expected = [
        ("added", "repo/1001"),
        ("added", fid(1001, b"a.md")),
        ("added", fid(1001, b"b.md")),
        ("added", fid(1001, b"c.md")),
        ("added", f"repo/1001/commit/{shas[0]}"),
        ("added", f"repo/1001/commit/{shas[1]}"),
        ("added", "repo/1001/issue/1"),  # M05-8: the threads after the Git part
        ("added", "repo/1001/pull/2"),
    ]
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", limit)
    name = "synthetic-repo-1001"
    listed = threads(1001, [issue(1, name=name)], [pull(2, 1001, name=name)], times=50)
    remotes = {git_url(name_of(1001)): tmp_path / "1001.git"}
    built = git_run(tmp_path, [*listed, *served(record(1001))], remotes, source_id=uuid4())
    batches = await drain(built.connector, built.source)
    assert summary(flat(batches)) == expected
    assert recorder.keys() == ["r1001"]
    kinds = [batch.next_checkpoint.value.split(":")[1] for batch in batches]
    assert kinds[-1] == "start"
    if limit == 1:
        # the repository part, the sync (M05-11: at :0), then every Git entry and every thread,
        # each resuming in its own part
        assert kinds[:-1] == ["repo", "git", "git", "git", "git", "git", "git", "thread"]
    assert all(kind in ("repo", "git", "thread") for kind in kinds[:-1])


async def test_replay_same_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await repository(tmp_path / "1001.git", [{b"a.md": b"a\n", b"b.md": b"b\n"}])
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 2)
    built = rig(tmp_path, [record(1001)], uuid4())
    first = await built.connector.changes(built.source, None)
    assert first.next_checkpoint.value.startswith("v3:git:1001:-:")
    again = await built.connector.changes(built.source, first.next_checkpoint)
    replay = await built.connector.changes(built.source, first.next_checkpoint)
    assert list(again.changes) == list(replay.changes)
    assert [c.change_key for c in again.changes] == [c.change_key for c in replay.changes]
    assert all(c.change_key.startswith("gh2:") for c in again.changes)


async def test_readd_new_key(tmp_path: Path) -> None:
    path = tmp_path / "1001.git"
    await repository(path, [{b"a.md": b"same\n", b"b.md": b"b\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    first = await drain(built.connector, built.source)
    await add_commits(path, [{b"a.md": None}])
    second = await drain(built.connector, built.source)
    await add_commits(path, [{b"a.md": b"same\n"}])
    third = await drain(built.connector, built.source)
    target = fid(1001, b"a.md")

    def of(batches: list[ChangeBatch]) -> Change:
        (change,) = (c for c in flat(batches) if c.external_id == target)
        return change

    assert of(second).kind == "deleted"
    assert of(third).kind == "added"
    assert of(third).source_revision == of(first).source_revision
    assert of(third).change_key != of(first).change_key


SHA = "a" * 40


@pytest.mark.parametrize(
    "value",
    [
        "v4:start",
        "v3:git:7:-:-:1",
        "v3:git:7:-:-:0",
        f"v3:git:7:{SHA}:{SHA}:00",
        f"v3:git:7:{SHA}:{SHA}:01",
        f"v3:git:7:{SHA}:{SHA}:{MAX_DECIMAL + 1}",
        f"v3:git:7:{SHA}:{SHA}:" + "9" * 19,
        "v3:repo:07",
        "v3:thread:7",
        "v2:after:7",
        f"v2:in:7:{SHA}:{SHA}:1",
        "v3:repo:" + "9" * 4087,
    ],
)
async def test_malformed_checkpoint_starts_pass(tmp_path: Path, value: str) -> None:
    await repository(tmp_path / "7.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path, [record(7)], uuid4())
    changes = flat(await drain(built.connector, built.source, value))
    assert summary(changes)[:2] == [("added", "repo/7"), ("added", fid(7, b"a.md"))]
    assert len(value) <= 4096


def _checked(built: GitRig) -> Any:
    registry = Registry()
    registry.register("github", lambda: built.connector)
    return registry.get("github")()


async def test_values_pass_kit_rules(tmp_path: Path) -> None:
    long_path = b"long-" + b"x" * 2100 + b".txt"
    files = {
        b"bad-\xff\xfe.txt": b"invalid utf-8 name\n",
        b"surrogate-\xed\xa0\x80.txt": b"lone surrogate bytes\n",
        long_path: b"over the id bound\n",
        b"plain.md": b"plain\n",
    }
    await repository(tmp_path / "1001.git", [files])
    built = rig(tmp_path, [record(1001)], uuid4())
    changes: list[Change] = []
    for batch in await drain(built.connector, built.source):  # first: the mirror is new
        page, checkpoint, _ = kit.change_batch(batch)
        kit.batch_text(page, checkpoint)
        changes.extend(page)
    listed = {change.external_id for change in changes}
    assert fid(1001, b"bad-\xff\xfe.txt") in listed
    assert fid(1001, b"surrogate-\xed\xa0\x80.txt") in listed
    found = await built.connector.discover(built.source)
    kit.discovery(found)
    kit.discovery_text(found)
    collections = {c.external_id for c in found.collections}
    assert {item.collection_id for item in found.items} <= collections
    assert {change.collection_id for change in changes} <= collections
    skipped = [item for item in found.items if item.status == "skipped"]
    assert [item.reason for item in skipped] == ["path_too_long"]
    checked = _checked(built)  # the registry's CheckedConnector applies every rule again
    assert len((await checked.discover(built.source)).items) == len(found.items)
    assert len((await checked.changes(built.source, None)).changes) == 1  # unchanged now
    assert all(not external_id.startswith("repo/1001/file-sha256/") for external_id in listed)


# ---- M05-11: a batch ends right after a mirror sync; ``v3:git:<id>:<old>:<new>:0`` -----------


def keyed(changes: Sequence[Change]) -> list[tuple[str, str, str]]:
    return [(change.kind, change.external_id, change.change_key) for change in changes]


async def test_batch_ends_after_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "1001.git"
    (old,) = await repository(path, [{b"a.md": b"a\n", b"gone.md": b"g\n"}])
    source_id = uuid4()
    built = rig(tmp_path, [record(1001)], source_id)
    await drain(built.connector, built.source)
    (new,) = await add_commits(path, [{b"a.md": b"a changed\n", b"gone.md": None}])
    checked = count_syncs(monkeypatch)
    first = await built.connector.changes(built.source, None)
    assert checked == ["r1001"]
    assert not first.complete
    assert first.next_checkpoint == Checkpoint(f"v3:git:1001:{old}:{new}:0")
    assert summary(list(first.changes)) == [("added", "repo/1001")]  # nothing of the Git list
    replayed = await rig(tmp_path, [record(1001)], source_id).connector.changes(built.source, None)
    assert keyed(replayed.changes) == keyed(first.changes)  # the same changes and keys
    listing = await built.connector.changes(built.source, first.next_checkpoint)
    again = await rig(tmp_path, [record(1001)], source_id).connector.changes(
        built.source, first.next_checkpoint
    )
    assert checked == ["r1001", "r1001"]  # the replay synced; the two :0 reads did not
    assert summary(list(listing.changes)) == [
        ("added", fid(1001, b"a.md")),
        ("deleted", fid(1001, b"gone.md")),
        ("added", f"repo/1001/commit/{new}"),
    ]
    assert keyed(again.changes) == keyed(listing.changes)
    assert listing.complete
    assert again.next_checkpoint == listing.next_checkpoint == Checkpoint("v3:start")


async def test_batch_ends_after_marker_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository(tmp_path / "1001.git", [{b"big.bin": random.Random(1).randbytes(1_300_000)}])
    (other,) = await repository(tmp_path / "1002.git", [{b"b.md": b"b\n"}])
    remotes = {git_url(name_of(n)): tmp_path / f"{n}.git" for n in (1001, 1002)}
    built = git_run(
        tmp_path,
        served(record(1001), record(1002)),
        remotes,
        source_id=uuid4(),
        git_max_mirror_bytes=1024**2,
    )
    checked = count_syncs(monkeypatch)
    first = await built.connector.changes(built.source, None)
    assert checked == ["r1001"]
    assert not first.complete
    assert first.next_checkpoint == Checkpoint("v3:thread:1001:0")  # too_large: no Git list
    assert summary(list(first.changes)) == [("added", "repo/1001")]
    rest = await drain(built.connector, built.source, first.next_checkpoint.value)
    assert checked == ["r1001", "r1002"]
    assert summary(flat(rest)) == [
        ("added", "repo/1002"),
        ("added", fid(1002, b"b.md")),
        ("added", f"repo/1002/commit/{other}"),
    ]
    assert all(not c.external_id.startswith("repo/1001") for c in flat(rest))


async def test_batch_ends_after_unrelated_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "1001.git"
    (before,) = await repository(path, [{b"keep.md": b"k\n", b"gone.md": b"g\n"}])
    await repository(tmp_path / "1002.git", [{b"z.md": b"z\n"}])
    built = rig(tmp_path, [record(1001), record(1002)], uuid4())
    await drain(built.connector, built.source)
    new = await _orphaned(path, {b"keep.md": b"k\n", b"fresh.md": b"f\n"})
    checked = count_syncs(monkeypatch)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    first = await built.connector.changes(built.source, None)
    assert checked == ["r1001"]  # one checked sync: refused, removed, synced again
    assert recorder.keys() == ["r1001", "r1001"]
    assert not first.complete
    assert first.next_checkpoint == Checkpoint(f"v3:git:1001:-:{new}:0")
    assert before not in first.next_checkpoint.value
    assert summary(list(first.changes)) == [("added", "repo/1001")]
    second = await built.connector.changes(built.source, first.next_checkpoint)
    assert checked == ["r1001", "r1002"]
    assert summary(list(second.changes)) == [
        ("added", fid(1001, b"fresh.md")),
        ("added", fid(1001, b"keep.md")),
        ("added", f"repo/1001/commit/{new}"),
        ("added", "repo/1002"),
    ]


async def test_zero_resume_without_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (head,) = await repository(tmp_path / "1001.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    checked = count_syncs(monkeypatch)
    batches = await drain(built.connector, built.source, f"v3:git:1001:{'b' * 40}:{'c' * 40}:0")
    assert checked == ["r1001"]  # read as v3:repo:1001: one sync
    assert list(batches[0].changes) == []
    assert batches[0].next_checkpoint == Checkpoint(f"v3:git:1001:{head}:{head}:0")
    assert flat(batches) == []
    assert [batch.complete for batch in batches] == [False, True]


async def test_uncommitted_sync_loses_diff_until_reconcile(tmp_path: Path) -> None:
    """Decision 4, the accepted residual: the batch that synced is not committed, so the engine
    reads the earlier checkpoint again after the mirror moved."""
    path = tmp_path / "1001.git"
    await repository(path, [{b"a.md": b"a\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    (new,) = await add_commits(path, [{b"b.md": b"b\n"}])
    lost = await built.connector.changes(built.source, None)  # not committed
    assert lost.next_checkpoint.value.endswith(f":{new}:0")
    reread = await built.connector.changes(built.source, None)
    assert reread.next_checkpoint == Checkpoint(f"v3:git:1001:{new}:{new}:0")
    assert summary(list(reread.changes)) == [("added", "repo/1001")]
    rest = await drain(built.connector, built.source, reread.next_checkpoint.value)
    assert flat(rest) == []  # the Git diff is lost here; reconcile repairs it
    found = await built.connector.discover(built.source)
    assert fid(1001, b"b.md") in {item.ref.external_id for item in found.items}


@pytest.mark.parametrize("case", ["other", "other-new", "absent"])
async def test_forged_zero_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    (seven,) = await repository(tmp_path / "7.git", [{b"seven.md": b"7\n"}])
    eight = await repository(
        tmp_path / "8.git", [{b"eight.md": b"8\n"}, {b"eight-secret.md": b"synthetic\n"}]
    )
    built = rig(tmp_path, [record(7), record(8)], uuid4())
    await drain(built.connector, built.source)
    forged = {
        "other": f"v3:git:7:{eight[0]}:{eight[1]}:0",
        "other-new": f"v3:git:7:-:{eight[1]}:0",
        "absent": f"v3:git:7:{'d' * 40}:{'e' * 40}:0",
    }[case]
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    opened: list[str] = []
    original = MirrorStore.open

    async def spy(store: MirrorStore, key: str) -> Any:
        opened.append(key)
        return await original(store, key)

    monkeypatch.setattr(MirrorStore, "open", spy)
    batches = await drain(built.connector, built.source, forged)
    # read as v3:repo:7: a sync of r7's own key, which lists nothing (r7 is unchanged)
    assert batches[0].next_checkpoint == Checkpoint(f"v3:git:7:{seven}:{seven}:0")
    assert recorder.keys() == ["r7", "r8"]
    assert opened[0] == "r7"
    changes = flat(batches)
    assert summary(changes) == [("added", "repo/8")]
    assert all(not change.external_id.startswith("repo/7/") for change in changes)


def _org_of(values: list[dict[str, Any]], times: int) -> list[Exchange]:
    """The organisation and a two-page listing (100 per page) of ``values``, ``times`` times."""
    page2 = repos_url(page=2)
    found = [
        ok(org_url(), org_object(), times=times),
        ok(repos_url(), values[:100], (link(page2),), times=times),
        ok(page2, values[100:], times=times),
    ]
    return found + checks(*values, times=times) + no_threads(*values, times=times)


async def test_one_sync_per_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 3: a synthetic organisation of 120 repositories takes at least 120 batches per
    pass. The inventory (the organisation and its two listing pages) is read once (M05-20
    criterion 1), and the entry of every repository but the first is confirmed."""
    count = 120
    await repository(tmp_path / "shared.git", [{b"a.md": b"a\n"}])
    values = [record(n) for n in range(1001, 1001 + count)]
    remotes = {git_url(name_of(v["id"])): tmp_path / "shared.git" for v in values}
    built = git_run(tmp_path, _org_of(values, 2 * count), remotes, source_id=uuid4())
    checked = count_syncs(monkeypatch)
    per_batch: list[int] = []
    batches: list[ChangeBatch] = []
    checkpoint: Checkpoint | None = None
    while not batches or not batches[-1].complete:
        assert len(batches) <= 2 * count
        before = len(checked)
        batches.append(await built.connector.changes(built.source, checkpoint))
        per_batch.append(len(checked) - before)
        checkpoint = batches[-1].next_checkpoint
    assert max(per_batch) == 1  # at most one checked sync per batch
    assert sum(per_batch) == count
    assert len(batches) == count + 1 >= count
    asked = built.urls()
    inventory = [url for url in asked if url == org_url() or url.startswith(repos_url())]
    assert len(inventory) == 3
    records = [url for url in asked if url in {repo_url(value["id"]) for value in values}]
    assert len(records) == (count - 1) + count  # the confirmations and the checks
    assert len(asked) == 482 == len(inventory) + len(records) + 2 * count
    assert len(set(checked)) == count


def test_synced_checkpoint_forms() -> None:
    assert pass_policy.synced_checkpoint(7, (SHA, None)) == f"v3:git:7:{SHA}:-:0"
    assert pass_policy.synced_checkpoint(7, (None, SHA)) == f"v3:git:7:-:{SHA}:0"
    assert pass_policy.synced_checkpoint(7, (None, None)) == "v3:thread:7:0"
    assert pass_policy.synced_checkpoint(7, None) == "v3:thread:7:0"  # a decision 9 marker
    zero = pass_policy.parse(f"v3:git:7:{SHA}:{SHA}:0")
    assert (zero.kind, zero.repository_id, zero.old, zero.new, zero.count) == (
        "git",
        7,
        SHA,
        SHA,
        0,
    )
    for count, old, new in ((-1, SHA, SHA), (0, None, None)):
        with pytest.raises(ValueError, match="a count and at least one head"):
            pass_policy.git_checkpoint(7, old, new, count)


# ---- M05-13 criterion 3: no ``deleted`` for a ``file-sha256`` item the head still holds -------

LONG_KEPT = b"long-kept-" + b"x" * 2100 + b".txt"  # over the id bound: ``file-sha256`` items
LONG_GONE = b"long-gone-" + b"x" * 2100 + b".txt"


async def test_digest_kept_when_present(tmp_path: Path) -> None:
    path = tmp_path / "1001.git"
    files = {LONG_KEPT: b"one\n", LONG_GONE: b"two\n", b"a.md": b"a\n"}
    await repository(path, [files])
    built = rig(tmp_path, [record(1001)], uuid4())
    await drain(built.connector, built.source)
    (head,) = await add_commits(path, [{LONG_KEPT: b"one changed\n", LONG_GONE: None}])
    changes = flat(await drain(built.connector, built.source))
    assert summary(changes) == [
        ("added", "repo/1001"),
        ("deleted", paths.digest_id(1001, LONG_GONE)),
        ("added", f"repo/1001/commit/{head}"),
    ]
    found = await built.connector.discover(built.source)
    kept = [
        item for item in found.items if item.ref.external_id == paths.digest_id(1001, LONG_KEPT)
    ]
    assert [(item.status, item.reason) for item in kept] == [("skipped", "path_too_long")]


async def test_symlink_turn_is_gone_everywhere(tmp_path: Path) -> None:
    """A usable path that turns into a symlink is still ``deleted``, and ``fetch`` and
    ``permissions`` both answer ``ItemGone`` for it. The deletion's own ref has no revision: it
    gets no evidence either (M05-23)."""
    path = tmp_path / "1001.git"
    await repository(path, [{b"x.md": b"x\n", b"a.md": b"a\n"}])
    built = rig(tmp_path, [record(1001)], uuid4())
    first = flat(await drain(built.connector, built.source))
    (added,) = [change for change in first if change.external_id == fid(1001, b"x.md")]
    await add_commits(path, [{b"x.md": Symlink(b"a.md")}])
    changes = flat(await drain(built.connector, built.source))
    (deleted,) = [change for change in changes if change.external_id == fid(1001, b"x.md")]
    assert deleted.kind == "deleted"
    for ref, refusal in ((deleted.ref, PermissionUnknown), (added.ref, ItemGone)):
        with pytest.raises(ItemGone):
            await built.connector.fetch(built.source, ref)
        with pytest.raises(refusal):
            await built.connector.permissions(built.source, ref)
