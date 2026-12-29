"""Integrity and bounds of sync (M05-7 criterion 8). Real ``git`` against loopback servers, or
through the local transport with a recording runner where a check is isolated."""

from __future__ import annotations

import asyncio
import os
import random
import struct
import subprocess
import tracemalloc
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import trustme

from brain.core import git_calls, git_process, git_sync
from brain.core.connector_errors import FetchFailed, MirrorFailed, ResponseTooLarge
from brain.core.git_calls import GitCall, GitResult
from brain.core.git_process import ProcessRunner
from brain.testing.fake_git import AUTHOR, Commit, add_commits, local_mirrors, make_repository
from tests.core.git_servers import Behaviour, GitServer, git_server, run_git
from tests.core.git_support import (
    HOST,
    SOURCE,
    Pinned,
    RecordingRunner,
    ca,  # noqa: F401
    ca_file,
    entry,
    files_under,
    git,  # noqa: F401
    pinned,
    server_tls,
    subcommand,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
URL = "https://git.test/org/repo.git"
MiB = 1024 * 1024


def bad_commit(tree: str, parent: str) -> Commit:
    """A commit with a malformed author date: an fsck error (``badDate``)."""
    raw = (
        f"tree {tree}\nparent {parent}\n".encode()
        + b"author " + AUTHOR + b" notadate +0000\n"
        + b"committer " + AUTHOR + b" 1700000000 +0000\n\nbad\n"
    )  # fmt: skip
    return Commit(raw=raw)


def tree_of(repo: Path, commit: str) -> str:
    return run_git("rev-parse", f"{commit}^{{tree}}", cwd=repo).decode().strip()


def snapshot(mirror: Path) -> dict[str, bytes]:
    return {str(p.relative_to(mirror)): p.read_bytes() for p in files_under(mirror)}


def leftovers(root: Path) -> list[str]:
    folder = root / str(SOURCE)
    return sorted(n for n in os.listdir(folder) if n.startswith(".")) if folder.exists() else []


class Served:
    def __init__(self, tmp_path: Path, authority: trustme.CA, behaviour: Behaviour) -> None:
        self.root = tmp_path / "served"
        self.root.mkdir()
        self.repo = self.root / "repo.git"
        self.mirrors = tmp_path / "m"
        self.mirrors.mkdir()
        self.ca_path = ca_file(authority, tmp_path)
        self.behaviour = behaviour
        self.server: GitServer | None = None
        self.rig: Pinned | None = None

    def start(self, server: GitServer, **overrides: Any) -> Pinned:
        self.server = server
        self.rig = pinned(
            self.mirrors, allow=[entry(HOST, server.port)], ca_path=self.ca_path, **overrides
        )
        return self.rig

    @property
    def url(self) -> str:
        assert self.server is not None
        return self.server.url(HOST, "repo.git")

    @property
    def mirror(self) -> Path:
        return self.mirrors / str(SOURCE) / "r1.git"


@pytest.fixture
def served(tmp_path: Path, ca: trustme.CA) -> Served:  # noqa: F811
    return Served(tmp_path, ca, Behaviour())


@pytest.fixture
def tls(ca: trustme.CA) -> object:  # noqa: F811
    return server_tls(ca)


async def test_corrupt_object_refused(served: Served, tls: object) -> None:
    ids = await make_repository(served.repo, [{b"a": b"1"}])
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        rig = served.start(server)
        await rig.store.sync("r1", served.url, branches=["main"])
        before = snapshot(served.mirror)
        await add_commits(served.repo, [bad_commit(tree_of(served.repo, ids[0]), ids[0])])
        with pytest.raises(MirrorFailed) as info:
            await rig.store.sync("r1", served.url, branches=["main"])
        assert info.value.reason == "integrity"
        assert snapshot(served.mirror) == before
        assert leftovers(served.mirrors) == []


async def test_dumb_http_refused(served: Served, tls: object) -> None:
    ids = await make_repository(served.repo, [{b"a": b"1"}])
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        rig = served.start(server)
        await rig.store.sync("r1", served.url, branches=["main"])
        before = snapshot(served.mirror)
        await add_commits(served.repo, [{b"b": b"2"}])
        run_git("update-server-info", cwd=served.repo)
        served.behaviour.mode = "dumb"
        for key in ("r1", "r2"):
            with pytest.raises(MirrorFailed) as info:
                await rig.store.sync(key, served.url, branches=["main"])
            assert info.value.reason == "integrity"
        assert snapshot(served.mirror) == before
        assert not (served.mirrors / str(SOURCE) / "r2.git").exists()
        assert leftovers(served.mirrors) == []
        # Only info/refs was asked for: no object or pack was downloaded.
        assert not any("/objects/" in seen.path for seen in server.requests)
    mirror = await rig.store.open("r1")
    assert mirror is not None
    assert await mirror.head("main") == ids[0]


@pytest.mark.parametrize("packed", [False, True])
async def test_dumb_http_bad_commit_refused(served: Served, tls: object, packed: bool) -> None:
    ids = await make_repository(served.repo, [{b"a": b"1"}])
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        rig = served.start(server)
        await rig.store.sync("r1", served.url, branches=["main"])
        before = snapshot(served.mirror)
        await add_commits(served.repo, [bad_commit(tree_of(served.repo, ids[0]), ids[0])])
        if packed:
            run_git("-c", "fsck.badDate=ignore", "repack", "-a", "-d", "-q", cwd=served.repo)
        run_git("update-server-info", cwd=served.repo)
        served.behaviour.mode = "dumb"
        with pytest.raises(MirrorFailed) as info:
            await rig.store.sync("r1", served.url, branches=["main"])
        assert info.value.reason == "integrity"
        assert snapshot(served.mirror) == before
        assert leftovers(served.mirrors) == []


async def test_smart_then_dumb_refused(served: Served, tls: object) -> None:
    ids = await make_repository(served.repo, [{b"a": b"1"}])
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        rig = served.start(server)
        await rig.store.sync("r1", served.url, branches=["main"])
        before = snapshot(served.mirror)
        await add_commits(served.repo, [{b"b": b"2"}])
        # Packed, so the dumb fetch receives one pack. Its walker still leaves empty fan-out
        # directories, which the layout check would refuse; the runner removes them, so only
        # the fetch's own trace check stands between the dumb transfer and the mirror.
        run_git("repack", "-a", "-d", "-q", cwd=served.repo)
        run_git("update-server-info", cwd=served.repo)
        served.behaviour.mode = "smart_then_dumb"
        server.info_refs = 0

        async def answer(call: GitCall) -> GitResult | None:
            if subcommand(call) != "fetch":
                return None
            result = await ProcessRunner(4).run(call)
            for fan_out in (_quarantine(call) / "objects").iterdir():
                if len(fan_out.name) == 2 and not any(fan_out.iterdir()):
                    fan_out.rmdir()
            return result

        rig = served.start(server, runner=RecordingRunner(answer=answer))
        with pytest.raises(MirrorFailed) as info:
            await rig.store.sync("r1", served.url, branches=["main"])
        assert info.value.reason == "integrity"
        assert server.info_refs >= 2  # the fetch ran, and was answered dumb
        assert snapshot(served.mirror) == before
        assert leftovers(served.mirrors) == []
    mirror = await rig.store.open("r1")
    assert mirror is not None
    assert await mirror.head("main") == ids[0]


# --- The quarantine's own checks, each isolated with a recording runner ---------------------


def _git_env(git_dir: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "GIT_DIR": str(git_dir), "HOME": "/nonexistent",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}  # fmt: skip


def _quarantine(call: GitCall) -> Path:
    for arg in call.argv:
        if isinstance(arg, str) and arg.startswith("--git-dir="):
            return Path(arg.removeprefix("--git-dir="))
    raise AssertionError("no --git-dir")


def _write_bad_pack(folder: Path, scratch: Path, ids: list[str], repo: Path) -> None:
    """A pack holding a commit that fsck rejects, written into ``folder``."""
    raw = bad_commit(tree_of(repo, ids[-1]), ids[-1]).raw
    assert raw is not None
    env = _git_env(scratch)
    subprocess.run(["git", "init", "-q", "--bare", str(scratch)], env=env, check=True)
    sha = subprocess.run(
        ["git", "hash-object", "-t", "commit", "-w", "--literally", "--stdin"],
        input=raw, env=env, capture_output=True, check=True,
    ).stdout  # fmt: skip
    subprocess.run(
        ["git", "pack-objects", "-q", str(folder / "pack")], input=sha, env=env, check=True
    )
    for path in folder.iterdir():  # keep only the .pack, as a fetch would leave more
        if path.suffix != ".pack":
            path.unlink()


def _pack_only(folder: Path, repo: Path, objects: bytes) -> None:
    """Replace the packs in ``folder`` with one holding exactly ``objects`` (from ``repo``)."""
    for path in folder.iterdir():
        path.unlink()
    subprocess.run(
        ["git", "pack-objects", "-q", str(folder / "pack")], input=objects,
        env=_git_env(repo), check=True, capture_output=True,
    )  # fmt: skip


async def _isolated(tmp_path: Path, tamper: str) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "m"
    root.mkdir()

    async def answer(call: GitCall) -> GitResult | None:
        name = subcommand(call)
        if name == "fetch":
            result = await ProcessRunner(4).run(call)
            quarantine = _quarantine(call)
            folder = quarantine / "objects" / "pack"
            if tamper == "loose":
                subprocess.run(
                    ["git", "hash-object", "-w", "--stdin"], input=b"loose\n",
                    env=_git_env(quarantine), check=True, capture_output=True,
                )  # fmt: skip
            elif tamper == "bad_pack":
                _write_bad_pack(folder, tmp_path / "scratch", ids, repo)
            else:  # incomplete: the new commit without its tree
                tip = run_git("rev-parse", "refs/heads/main", cwd=repo)
                _pack_only(folder, repo, tip)
            return result
        if name == "index-pack" and tamper == "incomplete":
            # index-pack --strict would refuse the missing link itself; without --strict here,
            # only the rev-list check stands between the incomplete pack and the mirror.
            argv = tuple(arg for arg in call.argv if arg != "--strict")
            return await ProcessRunner(4).run(replace(call, argv=argv))
        return None

    runner = RecordingRunner(answer=answer)
    store = local_mirrors(SOURCE, root, {URL: repo})
    await store.sync("r1", URL, branches=["main"])
    store = local_mirrors(SOURCE, root, {URL: repo}, runner=runner)
    mirror = root / str(SOURCE) / "r1.git"
    before = snapshot(mirror)
    await add_commits(repo, [{b"b": b"2"}])
    with pytest.raises(MirrorFailed) as info:
        await store.sync("r1", URL, branches=["main"])
    assert info.value.reason == "integrity"
    assert snapshot(mirror) == before
    assert leftovers(root) == []
    assert "fetch" in runner.subcommands()


@pytest.mark.parametrize("tamper", ["loose", "bad_pack", "incomplete"])
async def test_quarantine_checks(tmp_path: Path, tamper: str) -> None:
    await _isolated(tmp_path, tamper)


# --- A forged index never maps one object id to another's data (review carry-over) ----------


def _forge_index(index: Path, first: str, second: str) -> None:
    """Swap the pack offsets (and CRCs) of ``first`` and ``second`` in a v2 ``.idx``."""
    data = bytearray(index.read_bytes())
    assert data[:8] == b"\xfftOc\x00\x00\x00\x02"
    count = struct.unpack(">I", data[8 + 255 * 4 : 8 + 256 * 4])[0]
    names = 8 + 256 * 4
    crcs = names + count * 20
    offsets = crcs + count * 4
    order = [bytes(data[names + i * 20 : names + (i + 1) * 20]).hex() for i in range(count)]
    i, j = order.index(first), order.index(second)
    for base in (crcs, offsets):
        a = data[base + i * 4 : base + i * 4 + 4]
        b = data[base + j * 4 : base + j * 4 + 4]
        data[base + i * 4 : base + i * 4 + 4] = b
        data[base + j * 4 : base + j * 4 + 4] = a
    # Git writes the index read-only; replace it (the directory is writable) rather than open it,
    # so the forgery also works when the tests do not run as root.
    index.unlink()
    index.write_bytes(bytes(data))


async def test_forged_index_is_never_used(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "m"
    root.mkdir()
    x_content, b_content = b"synthetic x content\n", b"synthetic b content, longer\n"
    x = run_git("hash-object", "--stdin", input=x_content).decode().strip()
    b = run_git("hash-object", "--stdin", input=b_content).decode().strip()
    forged: list[bool] = []

    async def answer(call: GitCall) -> GitResult | None:
        if subcommand(call) != "fetch":
            return None
        result = await ProcessRunner(4).run(call)
        quarantine = _quarantine(call)
        for index in (quarantine / "objects" / "pack").glob("*.idx"):
            _forge_index(index, x, b)
            shown = subprocess.run(
                ["git", "cat-file", "blob", x], env=_git_env(quarantine), capture_output=True,
                check=False,
            ).stdout  # fmt: skip
            forged.append(shown == b_content)  # the forgery works on Git that trusts it
        return result

    store = local_mirrors(SOURCE, root, {URL: repo})
    await store.sync("r1", URL, branches=["main"])
    ids = await add_commits(repo, [{b"x": x_content, b"b": b_content}])
    store = local_mirrors(SOURCE, root, {URL: repo}, runner=RecordingRunner(answer=answer))
    assert await store.sync("r1", URL, branches=["main"]) == {"main": ids[0]}
    assert forged == [True]
    mirror = await store.open("r1")
    assert mirror is not None
    assert await mirror.blob(x, max_bytes=100) == x_content
    assert await mirror.blob(b, max_bytes=100) == b_content
    assert await mirror.read_path(ids[0], b"x", max_bytes=100) == x_content


# --- Size, branches, time, cancellation, locks, processes, stderr ----------------------------


async def test_many_small_objects_land_in_one_pack(served: Served, tls: object) -> None:
    files = {f"f{n:03}".encode(): f"synthetic {n}\n".encode() for n in range(498)}
    ids = await make_repository(served.repo, [files])
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        rig = served.start(server)
        assert await rig.store.sync("r1", served.url, branches=["main"]) == {"main": ids[0]}
    counted = run_git("count-objects", "-v", cwd=served.mirror).decode()
    assert "count: 0\n" in counted
    in_pack = int(next(line for line in counted.splitlines() if line.startswith("in-pack:"))[9:])
    assert in_pack == 500
    loose = [p for p in (served.mirror / "objects").iterdir() if len(p.name) == 2]
    assert all(not any(p.iterdir()) for p in loose)
    assert list((served.mirror / "objects" / "pack").glob("pack-*.pack"))
    assert not list((served.mirror / "objects" / "pack").glob("*.keep"))
    # Git keeps a pack of 100 objects or more by default (`fetch.unpackLimit` 100), so the 500
    # alone would pass without the store's `unpackLimit=1`: a three-object fetch must land in a
    # pack as well, never as loose objects (which the quarantine would refuse).
    more = await add_commits(served.repo, [{b"small": b"synthetic small\n"}])
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        rig = served.start(server)
        assert await rig.store.sync("r1", served.url, branches=["main"]) == {"main": more[0]}
    counted = run_git("count-objects", "-v", cwd=served.mirror).decode()
    assert "count: 0\n" in counted
    assert len(list((served.mirror / "objects" / "pack").glob("pack-*.pack"))) == 2


async def test_missing_and_deleted_branches(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    main = await make_repository(repo, [{b"a": b"1"}])
    dev = await add_commits(repo, [{b"d": b"1"}], branch="dev")
    root = tmp_path / "m"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: repo})
    heads = await store.sync("r1", URL, branches=["main", "dev", "nope", "x/main"])
    assert heads == {"main": main[0], "dev": dev[0], "nope": None, "x/main": None}
    run_git("update-ref", "-d", "refs/heads/dev", cwd=repo)
    more = await add_commits(repo, [{b"b": b"2"}])
    assert await store.sync("r1", URL, branches=["main", "dev"]) == {"main": more[0], "dev": None}
    mirror = await store.open("r1")
    assert mirror is not None
    assert await mirror.head("dev") is None
    assert await mirror.has_commit(dev[0])  # objects stay until a later repack
    refs = run_git("for-each-ref", "--format=%(refname)", cwd=root / str(SOURCE) / "r1.git")
    assert refs.decode().split() == ["refs/heads/main"]
    # Nothing but the named branches is ever fetched.
    run_git("update-ref", "refs/heads/other", more[0], cwd=repo)
    run_git("update-ref", "refs/tags/v1", more[0], cwd=repo)
    run_git("update-ref", "refs/pull/1/head", more[0], cwd=repo)
    await store.sync("r1", URL, branches=["main"])
    refs = run_git("for-each-ref", "--format=%(refname)", cwd=root / str(SOURCE) / "r1.git")
    history, *rest = refs.decode().split()  # the name has its own tests (M12-108)
    assert history.startswith("refs/brain/history/")
    assert rest == ["refs/brain/synced", "refs/heads/main"]


async def test_oversized_mirror_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    big = random.Random(7).randbytes(MiB + MiB // 2)
    await make_repository(repo, [{b"big": big}])
    root = tmp_path / "m"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: repo}, git_max_mirror_bytes=MiB)
    with pytest.raises(ResponseTooLarge):
        await store.sync("r1", URL, branches=["main"])
    assert not (root / str(SOURCE) / "r1.git").exists()
    assert leftovers(root) == []


async def test_size_bound_is_exact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "m"
    root.mkdir()
    size = 2 * MiB
    monkeypatch.setattr(git_sync, "tree_bytes", lambda *paths: size)
    at = local_mirrors(SOURCE, root, {URL: repo}, git_max_mirror_bytes=size)
    assert await at.sync("r1", URL, branches=["main"]) == {"main": ids[0]}
    more = await add_commits(repo, [{b"b": b"2"}])
    under = local_mirrors(SOURCE, root, {URL: repo}, git_max_mirror_bytes=size - 1)
    with pytest.raises(ResponseTooLarge):
        await under.sync("r1", URL, branches=["main"])
    mirror = root / str(SOURCE) / "r1.git"
    assert mirror.exists()  # refused at the quarantine: the mirror is as it was
    assert leftovers(root) == []
    # Over the bound only after the sync: the mirror itself is removed.
    monkeypatch.setattr(git_sync, "tree_bytes", lambda *paths: size if len(paths) == 1 else 0)
    with pytest.raises(ResponseTooLarge):
        await under.sync("r1", URL, branches=["main"])
    assert not mirror.exists()
    del more


def _children(home: Path) -> set[int]:
    """Live processes whose environment has ``HOME=<home>`` (the store's git children)."""
    needle = f"HOME={home}".encode() + b"\x00"
    found: set[int] = set()
    for entry_ in os.listdir("/proc"):
        if not entry_.isdigit():
            continue
        try:
            environ = Path(f"/proc/{entry_}/environ").read_bytes()
        except OSError:
            continue
        if needle in environ and _alive(int(entry_)):
            found.add(int(entry_))
    return found


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


async def _until(check: object, seconds: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        if check():  # type: ignore[operator]
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


@pytest.mark.parametrize("ending", ["timeout", "cancel"])
async def test_runner_kills_the_whole_group(tmp_path: Path, ending: str) -> None:
    """A process the call leaves in its group (a background child that outlives the leader) is
    killed with it, on the time-out and on cancellation."""
    home = tmp_path / "home"
    home.mkdir()
    call = GitCall(
        argv=("/bin/sh", "-c", "sleep 60 & sleep 60"),
        env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
        cwd=home,
        timeout=1.5 if ending == "timeout" else 60.0,
        max_bytes=1024 * 1024,
    )
    task = asyncio.create_task(ProcessRunner(2).run(call))
    await _until(lambda: len(_children(home)) >= 2)  # the shell and its background sleep
    pids = _children(home)
    started = asyncio.get_running_loop().time()
    if ending == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(FetchFailed) as info:
            await task
        assert info.value.reason == "timeout"
    await _until(lambda: not any(_alive(pid) for pid in pids), 5.0)
    assert _children(home) == set()
    # Not by waiting for the background child to end on its own (it sleeps 60 s).
    assert asyncio.get_running_loop().time() - started < 15


@pytest.mark.parametrize("ending", ["timeout", "cancel"])
async def test_stalled_server_kills_the_group(served: Served, tls: object, ending: str) -> None:
    await make_repository(served.repo, [{b"a": b"1"}])
    served.behaviour.stall = 30
    with git_server(served.root, tls=tls, behaviour=served.behaviour) as server:  # type: ignore[arg-type]
        timeout = 2.0 if ending == "timeout" else 60.0
        rig = served.start(server, git_timeout_seconds=timeout)
        home = Path(os.path.realpath(served.mirrors)) / ".home"
        task = asyncio.create_task(rig.store.sync("r1", served.url, branches=["main"]))
        await _until(lambda: len(_children(home)) >= 2)  # git and its remote helper
        pids = _children(home)
        if ending == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(FetchFailed) as info:
                await task
            assert info.value.reason == "timeout"
        await _until(lambda: not any(_alive(pid) for pid in pids), 5.0)
        assert _children(home) == set()
    assert not served.mirror.exists()
    assert leftovers(served.mirrors) == []


async def test_concurrent_syncs_serialise(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "m"
    root.mkdir()
    spans: list[tuple[str, float, float]] = []

    def timed(tag: str) -> RecordingRunner:
        async def answer(call: GitCall) -> GitResult:
            start = asyncio.get_running_loop().time()
            if subcommand(call) == "ls-remote":
                await asyncio.sleep(0.3)
            result = await ProcessRunner(4).run(call)
            spans.append((tag, start, asyncio.get_running_loop().time()))
            return result

        return RecordingRunner(answer=answer)

    one = local_mirrors(SOURCE, root, {URL: repo}, runner=timed("one"))
    two = local_mirrors(SOURCE, root, {URL: repo}, runner=timed("two"))
    results = await asyncio.gather(
        one.sync("r1", URL, branches=["main"]), two.sync("r1", URL, branches=["main"])
    )
    assert list(results) == [{"main": ids[0]}, {"main": ids[0]}]
    for tag in ("one", "two"):
        mine = [s for s in spans if s[0] == tag and s[2] - s[1] >= 0]
        others = [s for s in spans if s[0] != tag]
        first, last = min(s[1] for s in mine), max(s[2] for s in mine)
        # The other sync's calls (after the shared version check) lie wholly outside this span.
        assert all(o[2] <= first or o[1] >= last for o in others if o[2] - o[1] < 5)
    # With a short lock time-out the second waits, then is told the mirror is busy.
    slow = local_mirrors(
        SOURCE, root, {URL: repo}, runner=timed("slow"), git_lock_timeout_seconds=0.1
    )
    busy = local_mirrors(SOURCE, root, {URL: repo}, git_lock_timeout_seconds=0.1)
    held = asyncio.create_task(slow.sync("r1", URL, branches=["main"]))
    await asyncio.sleep(0.1)
    with pytest.raises(MirrorFailed) as info:
        await busy.sync("r1", URL, branches=["main"])
    assert info.value.reason == "busy"
    assert await held == {"main": ids[0]}


async def test_max_processes_never_exceeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo.git"
    await make_repository(repo, [{b"a": b"1"}, {b"b": b"2"}])
    root = tmp_path / "m"
    root.mkdir()
    running = {"now": 0, "most": 0}
    original = ProcessRunner._run

    async def counting(self: ProcessRunner, call: GitCall, trace_dir: Path | None) -> GitResult:
        running["now"] += 1
        running["most"] = max(running["most"], running["now"])
        try:
            await asyncio.sleep(0.01)
            return await original(self, call, trace_dir)
        finally:
            running["now"] -= 1

    monkeypatch.setattr(ProcessRunner, "_run", counting)
    stores = [local_mirrors(SOURCE, root, {URL: repo}, git_max_processes=2) for _ in range(6)]
    await asyncio.gather(
        *(store.sync(f"r{n}", URL, branches=["main"]) for n, store in enumerate(stores))
    )
    assert running["most"] == 2


async def test_stderr_bound() -> None:
    marker = b"SSL certificate problem"
    for padding, reason in (
        (git_process.MAX_STDERR - len(marker), ("fetch", "tls")),  # the marker ends at the bound
        (git_process.MAX_STDERR - len(marker) + 1, ("mirror", "git")),  # one byte past it
    ):
        script = f"head -c {padding} /dev/zero >&2; printf '%s' '{marker.decode()}' >&2"
        call = GitCall(
            argv=("/bin/sh", "-c", script),
            env={"PATH": "/usr/bin:/bin"},
            cwd=Path("/"),
            timeout=30,
            max_bytes=MiB,
        )
        result = await ProcessRunner(1).run(call)
        assert result.status == 0
        assert result.reason == reason


async def test_bounded_reads_keep_memory_within_the_bound() -> None:
    chunk = b"x" * (64 * 1024)
    for size, over in ((MiB, False), (MiB + 1, True), (8 * MiB, True)):
        reader = asyncio.StreamReader(limit=2**30)

        async def feed(reader: asyncio.StreamReader = reader, size: int = size) -> None:
            left = size
            while left > 0:
                reader.feed_data(chunk[: min(left, len(chunk))])
                left -= len(chunk)
                await asyncio.sleep(0)
            reader.feed_eof()

        tracemalloc.start()
        try:
            feeding = asyncio.create_task(feed())
            kept, was_over = await git_calls.read_bounded(reader, MiB)
            await feeding
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert len(kept) == (MiB if over else size)
        assert was_over is over
        assert peak < 3 * MiB
