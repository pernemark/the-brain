"""Unrelated history refused in ``sync`` on request (M05-9 criterion 4). Synthetic repositories,
built by ``make_repository`` and ``add_commits`` and synced through the local transport; the
remote behind the URL is switched by building a second store over the same root."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from brain.core import git_ancestry
from brain.core.connector_errors import InvalidValue, MirrorFailed
from brain.core.git_calls import GitCall, GitResult
from brain.core.git_mirror import MirrorStore
from brain.testing.fake_git import Commit, add_commits, local_mirrors, make_repository
from tests.core.git_support import GIT, SOURCE, RecordingRunner, git, subcommand  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
URL = "https://git.test/org/repo.git"
HEADS_ARGS = ("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/")
SYNCED_ARGS = (
    "for-each-ref",
    "--format=%(objectname) %(objecttype) %(refname)",
    "refs/brain/synced",
    "refs/brain/history/",
)


def _git(repo: Path, *args: str) -> str:
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    done = subprocess.run(
        [str(GIT), f"--git-dir={repo}", *args], capture_output=True, env=env, check=True
    )
    return done.stdout.decode("ascii")


def _changes(prefix: str, count: int) -> list[dict[bytes, bytes]]:
    return [{b"f": f"{prefix}{index}".encode()} for index in range(count)]


async def _repo(tmp_path: Path, name: str, count: int = 3) -> tuple[Path, list[str]]:
    path = tmp_path / f"{name}.git"
    return path, await make_repository(path, _changes(name, count))


class Keys:
    """The stores of one root, each serving the URL from another repository."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "mirrors"
        self.root.mkdir(exist_ok=True)
        self.runner = RecordingRunner()

    def store(self, repo: Path) -> MirrorStore:
        return local_mirrors(SOURCE, self.root, {URL: repo}, runner=self.runner)

    @property
    def mirror(self) -> Path:
        return self.root / str(SOURCE) / "r1.git"

    def refs(self, prefix: str) -> dict[str, str]:
        out = _git(self.mirror, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
        return dict(line.split(" ") for line in out.splitlines())

    def previous(self) -> dict[str, str]:
        refs = self.refs("refs/brain/")
        refs.pop("refs/brain/synced", None)
        return {k: v for k, v in refs.items() if not k.startswith("refs/brain/history/")}

    def objects(self) -> list[str]:
        base = self.mirror / "objects"
        return sorted(str(path.relative_to(base)) for path in base.rglob("*") if path.is_file())

    def temporaries(self) -> list[str]:
        folder = self.root / str(SOURCE)
        return [name for name in os.listdir(folder) if name.startswith((".q-", ".n-"))]

    def listings(self) -> set[tuple[object, ...]]:
        calls = [call for call in self.runner.calls if subcommand(call) == "for-each-ref"]
        return {tuple(call.argv[call.argv.index("for-each-ref") :]) for call in calls}

    def merge_bases(self) -> list[GitCall]:
        """The relatedness questions, without the history's ``--is-ancestor`` (M12-108)."""
        calls = [call for call in self.runner.calls if subcommand(call) == "merge-base"]
        return [call for call in calls if "--is-ancestor" not in call.argv]


async def test_default_unchanged(tmp_path: Path) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    b, b_ids = await _repo(tmp_path, "b")
    empty = tmp_path / "empty.git"
    await make_repository(empty, [])
    keys = Keys(tmp_path)
    assert await keys.store(a).sync("r1", URL, branches=["main"]) == {"main": a_ids[2]}
    assert keys.previous() == {}
    assert await keys.store(empty).sync("r1", URL, branches=["main"]) == {"main": None}
    assert keys.previous() == {}
    assert await keys.store(b).sync("r1", URL, branches=["main"]) == {"main": b_ids[2]}
    assert keys.previous() == {}
    assert keys.merge_bases() == []
    assert keys.listings() == {HEADS_ARGS, SYNCED_ARGS}
    # A previous ref left by a require_related emptying sync survives a default sync.
    await keys.store(empty).sync("r1", URL, branches=["main"], require_related=True)
    assert keys.previous() == {"refs/brain/previous/0": b_ids[2]}
    keys.runner.calls.clear()
    assert await keys.store(a).sync("r1", URL, branches=["main"]) == {"main": a_ids[2]}
    assert keys.previous() == {"refs/brain/previous/0": b_ids[2]}
    assert keys.merge_bases() == []
    assert keys.listings() == {HEADS_ARGS, SYNCED_ARGS}
    keys.runner.calls.clear()
    for bad in (1, "yes", None):
        store = keys.store(a)
        with pytest.raises(InvalidValue):
            await store.sync("r1", URL, branches=["main"], require_related=bad)  # type: ignore[arg-type]
    assert keys.runner.calls == []


async def test_fast_forward_and_force_push_accepted(tmp_path: Path) -> None:
    a, a_ids = await _repo(tmp_path, "a", 4)
    keys = Keys(tmp_path)
    store = keys.store(a)
    await store.sync("r1", URL, branches=["main"], require_related=True)
    forward = await add_commits(a, _changes("f", 1))
    assert await store.sync("r1", URL, branches=["main"], require_related=True) == {
        "main": forward[0]
    }
    rewritten = tmp_path / "rewritten.git"
    common = await make_repository(rewritten, _changes("a", 3))
    assert common == a_ids[:3]
    new = await add_commits(rewritten, _changes("x", 2))
    result = await keys.store(rewritten).sync("r1", URL, branches=["main"], require_related=True)
    assert result == {"main": new[1]}
    assert len(keys.merge_bases()) == 2


async def test_fork_passes(tmp_path: Path) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    fork = tmp_path / "fork.git"
    assert await make_repository(fork, _changes("a", 3)) == a_ids
    extra = await add_commits(fork, _changes("hostile", 2))
    result = await keys.store(fork).sync("r1", URL, branches=["main"], require_related=True)
    assert result == {"main": extra[1]}


async def test_unrelated_history_refused(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    b, b_ids = await _repo(tmp_path, "b")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    objects = keys.objects()
    store = keys.store(b)
    with (
        caplog.at_level(logging.WARNING, logger="brain.core.git"),
        pytest.raises(MirrorFailed) as info,
    ):
        await store.sync("r1", URL, branches=["main"], require_related=True)
    assert info.value.reason == "unrelated"
    assert str(info.value) == "the fetched Git history is unrelated to the mirror"
    assert keys.refs("refs/heads/") == {"refs/heads/main": a_ids[2]}
    assert keys.previous() == {}
    assert keys.objects() == objects
    assert keys.temporaries() == []
    records = [r for r in caplog.records if r.name == "brain.core.git"]
    assert len(records) == 1
    fields = getattr(records[0], "fields")  # noqa: B009
    assert set(fields) == {"source_id", "reason", "operation"}
    texts = [str(info.value), repr(info.value), records[0].getMessage(), str(fields)]
    for text in texts:
        for secret in (*a_ids, *b_ids, "r1", "main", URL, "git.test"):
            assert secret not in text


async def test_emptied_then_unrelated_refused(tmp_path: Path) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    b, _ = await _repo(tmp_path, "b")
    empty = tmp_path / "empty.git"
    await make_repository(empty, [])
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    result = await keys.store(empty).sync("r1", URL, branches=["main"], require_related=True)
    assert result == {"main": None}
    assert keys.refs("refs/heads/") == {}
    assert keys.previous() == {"refs/brain/previous/0": a_ids[2]}
    with pytest.raises(MirrorFailed) as info:
        await keys.store(b).sync("r1", URL, branches=["main"], require_related=True)
    assert info.value.reason == "unrelated"
    assert keys.refs("refs/heads/") == {}
    assert keys.previous() == {"refs/brain/previous/0": a_ids[2]}
    keys.runner.calls.clear()
    result = await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    assert result == {"main": a_ids[2]}
    assert keys.previous() == {}
    (update,) = [call for call in keys.runner.calls if subcommand(call) == "update-ref"]
    assert update.stdin is not None
    assert f"delete refs/brain/previous/0 {a_ids[2]}".encode() in update.stdin
    assert f"create refs/heads/main {a_ids[2]}".encode() in update.stdin


async def test_unrelated_new_branch_refused(tmp_path: Path) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    await add_commits(a, [Commit({b"g": b"orphan"}, orphan=True)], branch="dev")
    with pytest.raises(MirrorFailed) as info:
        await keys.store(a).sync("r1", URL, branches=["main", "dev"], require_related=True)
    assert info.value.reason == "unrelated"
    assert keys.refs("refs/heads/") == {"refs/heads/main": a_ids[2]}


async def test_new_branch_related_to_another_accepted(tmp_path: Path) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    renamed = tmp_path / "renamed.git"
    assert await make_repository(renamed, _changes("a", 3), branch="trunk") == a_ids
    more = await add_commits(renamed, _changes("t", 1), branch="trunk")
    store = keys.store(renamed)
    result = await store.sync("r1", URL, branches=["main", "trunk"], require_related=True)
    assert result == {"main": None, "trunk": more[0]}
    assert keys.refs("refs/heads/") == {"refs/heads/trunk": more[0]}
    assert keys.previous() == {}


async def test_first_sync_not_checked(tmp_path: Path) -> None:
    a, _ = await _repo(tmp_path, "a")
    b, b_ids = await _repo(tmp_path, "b")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    await keys.store(a).remove("r1")
    result = await keys.store(b).sync("r1", URL, branches=["main"], require_related=True)
    assert result == {"main": b_ids[2]}
    assert keys.merge_bases() == []


async def test_remove_then_fresh_sync(tmp_path: Path) -> None:
    a, _ = await _repo(tmp_path, "a")
    b, b_ids = await _repo(tmp_path, "b")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    with pytest.raises(MirrorFailed):
        await keys.store(b).sync("r1", URL, branches=["main"], require_related=True)
    await keys.store(b).remove("r1")
    result = await keys.store(b).sync("r1", URL, branches=["main"], require_related=True)
    assert result == {"main": b_ids[2]}
    assert keys.refs("refs/heads/") == {"refs/heads/main": b_ids[2]}


async def _orphans(repo: Path, names: list[str]) -> dict[str, str]:
    heads: dict[str, str] = {}
    for name in names:
        (sha,) = await add_commits(
            repo, [Commit({b"f": name.encode()}, orphan=True, message=name.encode())], branch=name
        )
        heads[name] = sha
    return heads


async def test_many_previous_heads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "many.git"
    await make_repository(repo, [])
    names = [f"b{index:02}" for index in range(20)]
    heads = await _orphans(repo, names)
    keys = Keys(tmp_path)
    store = keys.store(repo)
    for name in names:
        await store.sync("r1", URL, branches=[name])
    known = sorted(heads.values())
    assert len(set(known)) == 20
    # b05 moves onto a commit whose only ancestor among the 20 is the last id in sorted order.
    _git(repo, "update-ref", "refs/heads/b05", known[-1])
    (related,) = await add_commits(repo, _changes("r", 1), branch="b05")
    keys.runner.calls.clear()
    assert await store.sync("r1", URL, branches=["b05"], require_related=True) == {"b05": related}
    (call,) = keys.merge_bases()
    assert tuple(call.argv[call.argv.index("merge-base") :]) == (
        "merge-base",
        "--end-of-options",
        related,
        *known,
    )
    await add_commits(repo, [Commit({b"f": b"none"}, orphan=True, message=b"none")], branch="b06")
    with pytest.raises(MirrorFailed) as info:
        await store.sync("r1", URL, branches=["b06"], require_related=True)
    assert info.value.reason == "unrelated"
    assert keys.refs("refs/heads/")["refs/heads/b06"] == heads["b06"]
    await _previous_heads_bound(tmp_path / "bound", monkeypatch)


async def _previous_heads_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_path.mkdir()
    repo = tmp_path / "bound.git"
    await make_repository(repo, [])
    heads = await _orphans(repo, ["p0", "p1", "h0", "h1", "h2", "h3"])
    empty = tmp_path / "empty.git"
    await make_repository(empty, [])
    keys = Keys(tmp_path)
    await keys.store(repo).sync("r1", URL, branches=["p0", "p1"])
    await keys.store(empty).sync("r1", URL, branches=["p0", "p1"], require_related=True)
    assert set(keys.previous().values()) == {heads["p0"], heads["p1"]}
    await keys.store(repo).sync("r1", URL, branches=["h0", "h1", "h2"])
    monkeypatch.setattr(git_ancestry, "MAX_PREVIOUS_HEADS", 5)
    _git(repo, "update-ref", "refs/heads/h0", heads["p0"])
    (moved,) = await add_commits(repo, _changes("m", 1), branch="h0")
    result = await keys.store(repo).sync("r1", URL, branches=["h0"], require_related=True)
    assert result == {"h0": moved}  # 3 branch heads and 2 previous refs: 5 ids
    await keys.store(repo).sync("r1", URL, branches=["h3"])  # now 6 ids
    objects = keys.objects()
    (again,) = await add_commits(repo, _changes("n", 1), branch="h0")
    with pytest.raises(MirrorFailed) as info:
        await keys.store(repo).sync("r1", URL, branches=["h0"], require_related=True)
    assert info.value.reason == "too_many"
    assert keys.refs("refs/heads/")["refs/heads/h0"] == moved
    assert keys.objects() == objects
    assert again != moved


async def test_heads_and_previous_refs_together(tmp_path: Path) -> None:
    repo = tmp_path / "two.git"
    await make_repository(repo, [])
    heads = await _orphans(repo, ["main", "dev", "x"])
    empty = tmp_path / "empty.git"
    await make_repository(empty, [])
    keys = Keys(tmp_path)
    await keys.store(repo).sync("r1", URL, branches=["main", "dev"])
    await keys.store(empty).sync("r1", URL, branches=["main", "dev"], require_related=True)
    first = sorted([heads["main"], heads["dev"]])
    assert keys.previous() == {f"refs/brain/previous/{i}": sha for i, sha in enumerate(first)}
    # A default sync creates heads again: heads and previous refs coexist.
    await add_commits(repo, _changes("m", 1), branch="main")
    await add_commits(repo, _changes("d", 1), branch="dev")
    await keys.store(repo).sync("r1", URL, branches=["main", "dev"])
    now = keys.refs("refs/heads/")
    assert len(now) == 2
    assert len(keys.previous()) == 2
    await keys.store(empty).sync("r1", URL, branches=["main", "dev"], require_related=True)
    second = sorted(now.values())
    assert keys.previous() == {f"refs/brain/previous/{i}": sha for i, sha in enumerate(second)}
    # Three previous refs, then one deleted head: only index 0 is left.
    await keys.store(repo).remove("r1")
    await keys.store(repo).sync("r1", URL, branches=["main", "dev", "x"])
    await keys.store(empty).sync("r1", URL, branches=["main", "dev", "x"], require_related=True)
    assert len(keys.previous()) == 3
    await keys.store(repo).sync("r1", URL, branches=["x"])
    await keys.store(empty).sync("r1", URL, branches=["x"], require_related=True)
    assert keys.previous() == {"refs/brain/previous/0": heads["x"]}
    assert keys.refs("refs/heads/") == {}


def _merge_base_answer(status: int, stdout: bytes) -> RecordingRunner:
    async def answer(call: GitCall) -> GitResult | None:
        if subcommand(call) == "merge-base":
            return GitResult(status, stdout, False, ("mirror", "git"))
        return None

    return RecordingRunner(answer=answer)


@pytest.mark.parametrize(
    ("status", "stdout"),
    [
        (128, b""),
        (0, b""),
        (0, b"not an id\n"),
        (0, b"a" * 40 + b"\n" + b"b" * 40 + b"\n"),
        (1, b"a" * 40 + b"\n"),
    ],
    ids=["status-128", "empty", "not-an-id", "two-ids", "exit-1-with-output"],
)
async def test_merge_base_failure_is_not_related(
    tmp_path: Path, status: int, stdout: bytes
) -> None:
    a, a_ids = await _repo(tmp_path, "a")
    keys = Keys(tmp_path)
    await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    objects = keys.objects()
    await add_commits(a, _changes("f", 1))
    keys.runner = _merge_base_answer(status, stdout)
    with pytest.raises(MirrorFailed) as info:
        await keys.store(a).sync("r1", URL, branches=["main"], require_related=True)
    assert info.value.reason == "git"
    assert len(keys.merge_bases()) == 1
    assert keys.refs("refs/heads/") == {"refs/heads/main": a_ids[2]}
    assert keys.objects() == objects


async def test_merge_base_bounded(tmp_path: Path) -> None:
    repo = tmp_path / "four.git"
    await make_repository(repo, [])
    names = ["w", "x", "y", "z"]
    await _orphans(repo, names)
    keys = Keys(tmp_path)
    await keys.store(repo).sync("r1", URL, branches=names, require_related=True)
    for name in names[:3]:
        await add_commits(repo, _changes(name, 1), branch=name)
    keys.runner.calls.clear()
    await keys.store(repo).sync("r1", URL, branches=names, require_related=True)
    run = keys.runner.subcommands()
    assert run.count("merge-base") == 3
    last_rev_list = max(i for i, name in enumerate(run) if name == "rev-list")
    assert run[last_rev_list + 1 :] == ["merge-base"] * 3 + ["update-ref"]
    assert "log" not in run
