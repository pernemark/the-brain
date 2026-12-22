"""Reads of a mirror by object id (M05-7 criterion 9), on repositories built by ``make_repository``
and synced through the local transport."""

from __future__ import annotations

import dataclasses
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from brain.core import git_object_policy, git_reads
from brain.core.connector_api import Mirror
from brain.core.connector_errors import InvalidValue, MirrorFailed, ResponseTooLarge
from brain.core.git_calls import GitCall, GitResult
from brain.core.git_process import ProcessRunner
from brain.testing.fake_git import (
    BASE_TIME,
    Commit,
    Content,
    Executable,
    Submodule,
    Symlink,
    add_commits,
    local_mirrors,
    make_repository,
)
from tests.core.git_support import (  # noqa: F401
    GIT,
    SOURCE,
    Answer,
    RecordingRunner,
    git,
    git_version,
    subcommand,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
URL = "https://git.test/org/repo.git"
SUB = "c" * 40
LONG = b"synthetic line\n" * 20


async def _git(repo: Path, *args: str, stdin: bytes | None = None) -> str:
    """Plumbing on a test repository (synthetic data; no network, no config)."""
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    done = subprocess.run(
        [str(GIT), f"--git-dir={repo}", *args],
        input=stdin,
        capture_output=True,
        env=env,
        check=True,
    )
    return done.stdout.decode("ascii")


async def _mirror(tmp_path: Path, repo: Path, runner: RecordingRunner | None = None) -> Mirror:
    root = tmp_path / "mirrors"
    root.mkdir(exist_ok=True)
    store = local_mirrors(SOURCE, root, {URL: repo}, runner=runner)
    await store.sync("r1", URL, branches=["main"])
    mirror = await store.open("r1")
    assert mirror is not None
    return mirror


async def test_head_and_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            Commit({b"a": b"1"}, offset="+0530", when=BASE_TIME),
            Commit({b"a": b"2"}, offset="-1200", when=BASE_TIME + 3600, message=b"second\n"),
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    assert await mirror.head("main") == ids[1]
    assert await mirror.head("other") is None
    assert await mirror.has_commit(ids[0])
    assert not await mirror.has_commit("d" * 40)
    first, second = await mirror.commit(ids[0]), await mirror.commit(ids[1])
    assert first.parents == ()
    assert second.parents == (ids[0],)
    assert first.committed_at == datetime.fromtimestamp(BASE_TIME, UTC)
    assert second.committed_at == datetime.fromtimestamp(BASE_TIME + 3600, UTC)
    assert first.committed_at.tzinfo is UTC
    assert second.message == b"second\n"
    assert second.author_name == b"Synthetic Author"
    assert len(second.tree) == 40
    assert b"example.invalid" not in repr(second).encode()


async def test_tree_kinds(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {
                b"file": b"x",
                b"tool": Executable(b"#!/bin/sh\n"),
                b"link": Symlink(b"file"),
                b"sub": Submodule(SUB),
                b"dir/inner": b"y",
            }
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    entries = {entry.path: entry for entry in await mirror.tree(ids[0])}
    assert {path: (e.kind, e.mode) for path, e in entries.items()} == {
        b"file": ("blob", "100644"),
        b"tool": ("blob", "100755"),
        b"link": ("symlink", "120000"),
        b"sub": ("submodule", "160000"),
        b"dir/inner": ("blob", "100644"),
    }
    assert entries[b"file"].size == 1
    assert entries[b"link"].size is None
    assert entries[b"sub"].sha == SUB


async def test_changes_and_force_push(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {b"keep": b"k", b"edit": b"1", b"gone": b"g", b"old-name": LONG, b"kind": b"t"},
            {
                b"edit": b"2",
                b"gone": None,
                b"old-name": None,
                b"new-name": LONG,
                b"added": b"a",
                b"kind": Symlink(b"keep"),
            },
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    changes = await mirror.changes(ids[0], ids[1])
    seen = {(c.status, c.old_path, c.new_path) for c in changes}
    assert seen == {
        ("modified", b"edit", b"edit"),
        ("deleted", b"gone", None),
        ("renamed", b"old-name", b"new-name"),
        ("added", None, b"added"),
        ("type_changed", b"kind", b"kind"),
    }
    added = next(c for c in changes if c.status == "added")
    assert added.old_sha is None
    assert added.new_sha is not None
    # A force push to an unrelated history: the old commit stays readable (no gc runs).
    rewritten = await add_commits(repo, [Commit({b"fresh": b"f"}, orphan=True)])
    root = tmp_path / "mirrors"
    store = local_mirrors(SOURCE, root, {URL: repo})
    assert await store.sync("r1", URL, branches=["main"]) == {"main": rewritten[0]}
    unrelated = await mirror.changes(ids[1], rewritten[0])
    assert {c.status for c in unrelated} == {"deleted", "added"}
    assert await mirror.has_commit(ids[1])
    assert await mirror.head("main") == rewritten[0]


async def test_blob_size_checked_before_reading(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"x" * 100}])
    runner = RecordingRunner()
    mirror = await _mirror(tmp_path, repo, runner)
    (entry,) = await mirror.tree(ids[0])
    runner.calls.clear()
    with pytest.raises(ResponseTooLarge):
        await mirror.blob(entry.sha, max_bytes=99)
    reads = [call for call in runner.calls if subcommand(call) == "cat-file"]
    assert [call.argv[-3:] for call in reads] == [
        ("-t", "--end-of-options", entry.sha),
        ("-s", "--end-of-options", entry.sha),
    ]
    assert await mirror.blob(entry.sha, max_bytes=100) == b"x" * 100
    with pytest.raises(ResponseTooLarge):
        await mirror.read_path(ids[0], b"a", max_bytes=99)


async def test_read_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    names: dict[bytes, Content] = {
        b":/x": b"colon-slash",
        b":/y": b"sibling",
        b"*": b"star",
        b"b": b"star-sibling",
        b":(glob)*": b"glob",
        b":(glob)z": b"glob-sibling",
        b"a[1]": b"bracket",
        b"a1": b"bracket-sibling",
        b"\xff\xfe": b"non-utf-8",
        b"new\nline": b"newline",
        b"dir/file": b"in-dir",
        b"link": Symlink(b"dir/file"),
        b"sub": Submodule(SUB),
        b"tool": Executable(b"run"),
    }
    ids = await make_repository(repo, [names])
    mirror = await _mirror(tmp_path, repo)
    for path in (b":/x", b"*", b":(glob)*", b"a[1]", b"\xff\xfe", b"new\nline", b"dir/file"):
        content = names[path]
        assert await mirror.read_path(ids[0], path, max_bytes=100) == content, path
    assert await mirror.read_path(ids[0], b"tool", max_bytes=100) == b"run"
    for path in (b"missing", b"dir", b"link", b"sub", b"dir/missing", b"a[1]/x"):
        assert await mirror.read_path(ids[0], path, max_bytes=100) is None, path
    paths = {entry.path for entry in await mirror.tree(ids[0])}
    assert b"\xff\xfe" in paths
    assert b"new\nline" in paths


async def test_wrong_object_type(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    mirror = await _mirror(tmp_path, repo)
    commit = await mirror.commit(ids[0])
    (entry,) = await mirror.tree(ids[0])
    for call in (
        lambda: mirror.commit(commit.tree),
        lambda: mirror.tree(commit.tree),
        lambda: mirror.changes(ids[0], entry.sha),
        lambda: mirror.blob(ids[0], max_bytes=10),
        lambda: mirror.read_path(commit.tree, b"a", max_bytes=10),
    ):
        with pytest.raises(MirrorFailed) as info:
            await call()
        assert info.value.reason == "bad_object"
    with pytest.raises(MirrorFailed) as info:
        await mirror.commit("d" * 40)
    assert info.value.reason == "not_found"
    assert not await mirror.has_commit(commit.tree)


async def test_entry_and_change_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {b"a": b"1", b"b": b"2", b"c": b"3"},
            {b"a": b"4", b"b": b"5", b"c": b"6"},
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    monkeypatch.setattr(git_object_policy, "MAX_TREE_ENTRIES", 3)
    monkeypatch.setattr(git_object_policy, "MAX_CHANGES", 3)
    assert len(await mirror.tree(ids[0])) == 3
    assert len(await mirror.changes(ids[0], ids[1])) == 3
    monkeypatch.setattr(git_object_policy, "MAX_TREE_ENTRIES", 2)
    monkeypatch.setattr(git_object_policy, "MAX_CHANGES", 2)
    for call in (lambda: mirror.tree(ids[0]), lambda: mirror.changes(ids[0], ids[1])):
        with pytest.raises(MirrorFailed) as info:
            await call()
        assert info.value.reason == "too_many"


def test_path_bound_is_exact() -> None:
    sha = "a" * 40
    at = b"100644 blob " + sha.encode() + b"       1\t" + b"p" * 4096 + b"\x00"
    assert git_object_policy.tree_entries(at)[0].path == b"p" * 4096
    over = b"100644 blob " + sha.encode() + b"       1\t" + b"p" * 4097 + b"\x00"
    with pytest.raises(MirrorFailed) as info:
        git_object_policy.tree_entries(over)
    assert info.value.reason == "too_many"


# --- M05-9 decision 1: ``log`` ------------------------------------------------------------------


def _changes(count: int, prefix: bytes = b"c") -> list[Mapping[bytes, Content] | Commit]:
    return [{b"f": prefix + str(index).encode()} for index in range(count)]


async def _chain(
    tmp_path: Path, count: int, runner: RecordingRunner | None = None
) -> tuple[Mirror, list[str]]:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, _changes(count))
    return await _mirror(tmp_path, repo, runner), ids


def _is_batch(call: GitCall) -> bool:
    return subcommand(call) == "cat-file" and "--batch" in call.argv


def _rewrite(kind: str, change: Callable[[bytes], bytes]) -> Answer:
    """An answer that runs the call for real and rewrites the stdout of ``kind``'s call."""

    async def answer(call: GitCall) -> GitResult | None:
        hit = _is_batch(call) if kind == "batch" else subcommand(call) == kind
        if not hit:
            return None
        result = await ProcessRunner(4).run(call)
        return dataclasses.replace(result, stdout=change(result.stdout))

    return answer


def _drop_line(index: int) -> Callable[[bytes], bytes]:
    def change(output: bytes) -> bytes:
        lines = output.splitlines(keepends=True)
        del lines[index]
        return b"".join(lines)

    return change


def _records(output: bytes) -> list[bytes]:
    """The ``cat-file --batch`` records of ``output``, each with its header and newline."""
    found: list[bytes] = []
    while output:
        header, _, rest = output.partition(b"\n")
        size = int(header.split(b" ")[2])
        found.append(header + b"\n" + rest[: size + 1])
        output = rest[size + 1 :]
    return found


async def test_log_linear(tmp_path: Path) -> None:
    mirror, ids = await _chain(tmp_path, 5)
    assert [c.sha for c in await mirror.log(ids[4], limit=3)] == [ids[4], ids[3], ids[2]]
    full = await mirror.log(ids[4], limit=10)
    assert [c.sha for c in full] == list(reversed(ids))
    assert full[-1].parents == ()


async def test_log_first_parent_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    base = await make_repository(repo, _changes(2))
    await _git(repo, "update-ref", "refs/heads/side", base[1])
    side = await add_commits(repo, _changes(3, b"s"), branch="side")
    main = await add_commits(repo, _changes(1, b"m"))
    merge_raw = (
        f"tree {(await _git(repo, 'rev-parse', main[0] + '^{tree}')).strip()}\n"
        f"parent {main[0]}\nparent {side[2]}\n"
        "author A <a@example.invalid> 1700000000 +0000\n"
        "committer A <a@example.invalid> 1700000000 +0000\n\nmerge\n"
    ).encode()
    merge = await add_commits(repo, [Commit(raw=merge_raw)])
    mirror = await _mirror(tmp_path, repo)
    found = [c.sha for c in await mirror.log(merge[0], limit=10)]
    assert found == [merge[0], main[0], base[1], base[0]]
    assert not set(side) & set(found)


async def test_log_equals_commit(tmp_path: Path) -> None:
    mirror, ids = await _chain(tmp_path, 4)
    for limit in (1, 2, 4, 9):
        for element in await mirror.log(ids[3], limit=limit):
            assert element == await mirror.commit(element.sha)


async def test_log_bounds(tmp_path: Path) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 3, runner)
    commit = await mirror.commit(ids[2])
    runner.calls.clear()
    for limit in (0, -1, True, 1.0, "3", git_reads.MAX_LOG_COMMITS + 1):
        with pytest.raises(InvalidValue):
            await mirror.log(ids[2], limit=limit)  # type: ignore[arg-type]
    for head in ("HEAD", "HEAD~1", ids[2][:12]):
        with pytest.raises(InvalidValue):
            await mirror.log(head, limit=2)
    assert runner.calls == []
    assert git_reads.MAX_LOG_COMMITS == 1000
    assert len(await mirror.log(ids[2], limit=git_reads.MAX_LOG_COMMITS)) == 3
    for sha, reason in ((commit.tree, "bad_object"), ("d" * 40, "not_found")):
        with pytest.raises(MirrorFailed) as info:
            await mirror.log(sha, limit=2)
        assert info.value.reason == reason


async def test_log_process_count(tmp_path: Path) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 60, runner)
    seen: list[list[tuple[str | bytes, ...]]] = []
    for limit in (50, 2):
        runner.calls.clear()
        assert len(await mirror.log(ids[59], limit=limit)) == limit
        calls = [call for call in runner.calls if subcommand(call) != "version"]
        assert [subcommand(call) for call in calls] == ["cat-file", "rev-list", "cat-file"]
        tails = [tuple(call.argv[call.argv.index(subcommand(call)) :]) for call in calls]
        assert tails[0] == ("cat-file", "-t", "--end-of-options", ids[59])
        assert tails[1] == (
            "rev-list",
            "--first-parent",
            f"--max-count={limit}",
            "--end-of-options",
            ids[59],
        )
        assert tails[2] == ("cat-file", "--batch")
        assert calls[2].stdin == "".join(f"{sha}\n" for sha in ids[::-1][:limit]).encode()
        seen.append([tail[:1] for tail in tails])
    assert seen[0] == seen[1]


@pytest.mark.parametrize(
    ("case", "index", "limit"), [("first", 0, 10), ("middle", 2, 10), ("end", -1, 10)]
)
async def test_log_broken_chain_refused(tmp_path: Path, case: str, index: int, limit: int) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 5, runner)
    runner.answer = _rewrite("rev-list", _drop_line(index))
    with pytest.raises(MirrorFailed):
        await mirror.log(ids[4], limit=limit)


@pytest.mark.parametrize(
    "change",
    [
        lambda out, head: b"HEAD\n" + out,
        lambda out, head: out + b":/x\n",
        lambda out, head: out + head[:12].encode() + b"\n",
        lambda out, head: out + b"e" * 64 + b"\n",
        lambda out, head: out + head.encode() + b"\n",
        lambda out, head: out.upper(),
        lambda out, head: out.rstrip(b"\n"),
    ],
    ids=["HEAD", "colon", "abbreviated", "other-length", "repeated", "upper", "no-newline"],
)
async def test_log_rev_list_lines_checked(
    tmp_path: Path, change: Callable[[bytes, str], bytes]
) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 3, runner)
    runner.answer = _rewrite("rev-list", lambda out: change(out, ids[2]))
    runner.calls.clear()
    with pytest.raises(MirrorFailed) as info:
        await mirror.log(ids[2], limit=10)
    assert info.value.reason == "git"
    assert not any(_is_batch(call) for call in runner.calls)


def test_log_ids_length_must_match_head() -> None:
    long, short = "a" * 64, "b" * 40
    with pytest.raises(MirrorFailed):
        git_object_policy.log_ids(f"{long}\n{short}\n".encode(), long)
    with pytest.raises(MirrorFailed):
        git_object_policy.log_ids(f"{short}\n{long}\n".encode(), short)
    assert git_object_policy.log_ids(f"{short}\n".encode(), short) == (short,)


def _swap(output: bytes) -> bytes:
    records = _records(output)
    records[0], records[1] = records[1], records[0]
    return b"".join(records)


def _missing(output: bytes) -> bytes:
    records = _records(output)
    records[1] = records[1].split(b" ")[0] + b" missing\n"
    return b"".join(records)


def _tree_type(output: bytes) -> bytes:
    records = _records(output)
    records[1] = records[1].replace(b" commit ", b" tree ", 1)
    return b"".join(records)


@pytest.mark.parametrize(
    ("change", "reason"), [(_swap, "git"), (_missing, "git"), (_tree_type, "bad_object")]
)
async def test_log_batch_header_checked(
    tmp_path: Path, change: Callable[[bytes], bytes], reason: str
) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 3, runner)
    runner.answer = _rewrite("batch", change)
    with pytest.raises(MirrorFailed) as info:
        await mirror.log(ids[2], limit=3)
    assert info.value.reason == reason


async def test_log_batch_header_names_the_id(tmp_path: Path) -> None:
    # One record, of another commit: only the header's id tells it from the requested one.
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 3, runner)

    async def substitute(call: GitCall) -> GitResult | None:
        if not _is_batch(call):
            return None
        return await ProcessRunner(4).run(dataclasses.replace(call, stdin=f"{ids[1]}\n".encode()))

    runner.answer = substitute
    with pytest.raises(MirrorFailed) as info:
        await mirror.log(ids[2], limit=1)
    assert info.value.reason == "git"


async def test_log_bounded_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 3, runner)
    rev_list = 3 * 41
    sizes: dict[str, int] = {}

    async def measure(call: GitCall) -> GitResult | None:
        result = await ProcessRunner(4).run(call)
        if _is_batch(call):
            sizes["batch"] = len(result.stdout)
        return result

    runner.answer = measure
    await mirror.log(ids[2], limit=3)
    batch = sizes["batch"]
    assert batch > rev_list
    cases = (
        (rev_list - 1, "too_many", False),  # rev-list one byte over: the batch never starts
        (rev_list, "too_many", True),  # rev-list at its bound passes; the batch is over
        (batch - 1, "too_many", True),
        (batch, None, True),
    )
    for bound, reason, batch_ran in cases:
        monkeypatch.setattr(git_reads, "LISTING_BYTES", bound)
        runner.calls.clear()
        if reason is None:
            assert len(await mirror.log(ids[2], limit=3)) == 3
        else:
            with pytest.raises(MirrorFailed) as info:
                await mirror.log(ids[2], limit=3)
            assert info.value.reason == reason
        assert any(_is_batch(call) for call in runner.calls) == batch_ran
    monkeypatch.setattr(git_reads, "LISTING_BYTES", 1024**2)
    repo = tmp_path / "repo.git"
    largest = max([int(await _git(repo, "cat-file", "-s", sha)) for sha in ids])
    monkeypatch.setattr(git_reads, "COMMIT_BYTES", largest)
    assert len(await mirror.log(ids[2], limit=3)) == 3
    monkeypatch.setattr(git_reads, "COMMIT_BYTES", largest - 1)
    with pytest.raises(MirrorFailed) as info:
        await mirror.log(ids[2], limit=3)
    assert info.value.reason == "bad_object"


async def test_log_rev_list_failure(tmp_path: Path) -> None:
    runner = RecordingRunner()
    mirror, ids = await _chain(tmp_path, 3, runner)

    async def answer(call: GitCall) -> GitResult | None:
        if subcommand(call) == "rev-list":
            return GitResult(128, b"", False, ("mirror", "git"))
        return None

    runner.answer = answer
    with pytest.raises(MirrorFailed) as info:
        await mirror.log(ids[2], limit=3)
    assert info.value.reason == "git"
    assert str(info.value) == "the Git operation failed"
    assert not any(_is_batch(call) for call in runner.calls)


# --- M05-9 decision 2: one regular-file mode rule ---------------------------------------------


async def _raw_mode_commit(repo: Path, mode: str, name: bytes, content: bytes) -> tuple[str, str]:
    """A repository whose ``main`` holds one commit with a raw tree of one ``mode`` entry."""
    await make_repository(repo, [])
    blob = (await _git(repo, "hash-object", "-w", "--stdin", stdin=content)).strip()
    raw_tree = mode.encode() + b" " + name + b"\x00" + bytes.fromhex(blob)
    tree = (
        await _git(
            repo, "hash-object", "-t", "tree", "-w", "--literally", "--stdin", stdin=raw_tree
        )
    ).strip()
    raw = (
        f"tree {tree}\nauthor A <a@example.invalid> 1700000000 +0000\n"
        "committer A <a@example.invalid> 1700000000 +0000\n\nraw mode\n"
    ).encode()
    (commit,) = await add_commits(repo, [Commit(raw=raw)])
    return commit, blob


async def _raw_mode_case(tmp_path: Path, mode: str, name: bytes) -> str:
    """Sync the raw-mode commit; "canonical" if listed as ``100644`` and read, else "refused"."""
    repo = tmp_path / "repo.git"
    content = b"synthetic raw-mode content\n"
    commit, blob = await _raw_mode_commit(repo, mode, name, content)
    root = tmp_path / "mirrors"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: repo})
    refused: str | None = None
    try:
        await store.sync("r1", URL, branches=["main"])
    except MirrorFailed as error:
        refused = error.reason
    mirror = await store.open("r1")
    if refused is not None:
        assert refused == "integrity"
        assert mirror is None or await mirror.head("main") is None
        return "refused"
    assert mirror is not None
    (entry,) = await mirror.tree(commit)
    assert (entry.path, entry.mode, entry.kind, entry.sha) == (name, "100644", "blob", blob)
    assert await mirror.read_path(commit, name, max_bytes=100) == content
    assert await mirror.blob(entry.sha, max_bytes=100) == content
    return "canonical"


def _expected_raw_mode_outcome() -> set[str]:
    # git 2.43 (the Developer's, recorded in the pull request) canonicalises and syncs; another
    # version must give one of the two outcomes, never an entry listed and unreadable.
    return {"canonical"} if (git_version() or ())[:2] == (2, 43) else {"canonical", "refused"}


async def test_raw_mode_100664_is_canonical(tmp_path: Path) -> None:
    assert await _raw_mode_case(tmp_path, "100664", b"gw.txt") in _expected_raw_mode_outcome()


async def test_raw_mode_100600_is_canonical(tmp_path: Path) -> None:
    assert await _raw_mode_case(tmp_path, "100600", b"private.txt") in _expected_raw_mode_outcome()


async def test_tree_and_read_path_agree(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {
                b"file": b"x",
                b"tool": Executable(b"#!/bin/sh\n"),
                b"link": Symlink(b"file"),
                b"sub": Submodule(SUB),
                b"dir/inner": b"y",
                b"dir/deeper/run": Executable(b"go"),
            }
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    entries = await mirror.tree(ids[0])
    assert {entry.kind for entry in entries} == {"blob", "symlink", "submodule"}
    assert any(entry.mode == "100755" for entry in entries)
    for entry in entries:
        content = await mirror.read_path(ids[0], entry.path, max_bytes=100)
        assert (content is not None) == (entry.kind == "blob"), entry.path
        if content is not None:
            assert content == await mirror.blob(entry.sha, max_bytes=100)
