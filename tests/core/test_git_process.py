"""Child process hygiene (M05-7 criterion 5): exact argument lists and environment, nothing from
the worker's environment, no hook, no submodule. Real ``git`` against loopback servers."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
import trustme

from brain.core.git_calls import GitCall, GitResult
from brain.core.git_process import ProcessRunner
from brain.testing.fake_git import Submodule, add_commits, make_repository
from tests.core.git_servers import git_server
from tests.core.git_support import (
    GIT,
    HOST,
    SOURCE,
    RecordingRunner,
    ca,  # noqa: F401
    ca_file,
    entry,
    git,  # noqa: F401
    pinned,
    server_tls,
    subcommand,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]


def hardening(root: Path, git_dir: Path | None) -> list[str]:
    pairs = [
        f"core.hooksPath={root}/.hooks",
        "transfer.fsckObjects=true",
        "fetch.fsckObjects=true",
        "gc.auto=0",
        "maintenance.auto=false",
        "core.fsmonitor=false",
        "submodule.recurse=false",
        "protocol.version=2",
        "transfer.bundleURI=false",
        "credential.helper=",
    ]
    if git_dir is not None:
        pairs.append(f"safe.directory={git_dir}")
    return [item for pair in pairs for item in ("-c", pair)]


def environment(root: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": f"{root}/.home",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GIT_PROTOCOL_FROM_USER": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
        "GIT_LITERAL_PATHSPECS": "1",
    }


def git_dir(call: GitCall) -> Path | None:
    for arg in call.argv:
        if isinstance(arg, str) and arg.startswith("--git-dir="):
            return Path(arg.removeprefix("--git-dir="))
    return None


def tail(call: GitCall) -> list[str | bytes]:
    """The arguments after the subcommand's options prefix (``-c`` pairs and ``--git-dir``)."""
    argv = list(call.argv)[1:]
    while argv and argv[0] == "-c":
        argv = argv[2:]
    if argv and isinstance(argv[0], str) and argv[0].startswith("--git-dir="):
        argv = argv[1:]
    return argv


@pytest.fixture
def polluted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The worker's environment, set up to redirect, weaken or reconfigure Git if it leaked."""
    home = tmp_path / "worker-home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        '[url "https://elsewhere.test/"]\n\tinsteadOf = https://git.test\n'
        "[http]\n\tsslVerify = false\n"
    )
    for name, value in {
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "http_proxy": "http://127.0.0.1:9",
        "GIT_DIR": str(tmp_path / "nowhere"),
        "GIT_CONFIG_PARAMETERS": "'url.https://elsewhere.test/.insteadOf'='https://git.test'",
        "GIT_SSL_NO_VERIFY": "1",
        "GIT_SSH_COMMAND": "touch /tmp/never",
        "XDG_CONFIG_HOME": str(home),
        "HOME": str(home),
        "GIT_EXEC_PATH": str(tmp_path / "nowhere"),
    }.items():
        monkeypatch.setenv(name, value)
    return home


async def test_exact_arguments_and_environment(
    ca: trustme.CA,  # noqa: F811
    tmp_path: Path,
    polluted: Path,
) -> None:
    served = tmp_path / "served"
    served.mkdir()
    ids = await make_repository(served / "repo.git", [{b"a": b"1"}])
    root = tmp_path / "m"
    root.mkdir()
    real_root = Path(os.path.realpath(root))
    runner = RecordingRunner()
    with git_server(served, tls=server_tls(ca)) as server:
        rig = pinned(
            root, allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path), runner=runner
        )
        url = server.url(HOST, "repo.git")
        assert await rig.store.sync("r1", url, branches=["main", "dev"]) == {
            "main": ids[0],
            "dev": None,
        }
    bundles = list((real_root / ".ca").iterdir())
    assert len(bundles) == 1
    remote = [
        "-c", "fetch.unpackLimit=1", "-c", "transfer.unpackLimit=1",
        "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
        "-c", "http.followRedirects=false", "-c", "http.proxy=",
        "-c", "http.sslVerify=true", "-c", f"http.sslCAInfo={bundles[0]}",
        "-c", f"http.curloptResolve={HOST}:{server.port}:127.0.0.1",
    ]  # fmt: skip
    expected_env = environment(real_root)
    folder = real_root / str(SOURCE)
    calls = [call for call in runner.calls if subcommand(call) != "version"]
    names = [subcommand(call) for call in calls]
    assert names == [
        "init", "ls-remote", "for-each-ref", "for-each-ref", "init", "fetch", "for-each-ref",
        "count-objects", "index-pack", "rev-list", "update-ref",
    ]  # fmt: skip
    for call in runner.calls:
        assert call.argv[0] == str(GIT)
        assert dict(call.env) == expected_env
        expected = hardening(real_root, git_dir(call))
        assert list(call.argv[1 : 1 + len(expected)]) == expected
    fresh = Path(str(calls[0].argv[-1]))
    assert fresh.parent == folder
    assert fresh.name.startswith(".n-r1-")
    quarantine = Path(str(calls[4].argv[-1]))
    assert quarantine.name.startswith(".q-r1-")
    by_name = dict(zip(names, calls, strict=False))
    ls_remote = calls[1]
    assert git_dir(ls_remote) == fresh
    assert list(ls_remote.argv) == [
        str(GIT), *hardening(real_root, fresh), *remote, f"--git-dir={fresh}",
        "ls-remote", "--heads", "--end-of-options", url, "refs/heads/main", "refs/heads/dev",
    ]  # fmt: skip
    fetch = by_name["fetch"]
    assert list(fetch.argv) == [
        str(GIT), *hardening(real_root, quarantine), *remote, f"--git-dir={quarantine}",
        "fetch", "--quiet", "--atomic", "--no-tags", "--no-recurse-submodules",
        "--no-write-fetch-head", "--no-auto-gc", "--no-auto-maintenance",
        "--no-show-forced-updates", "--end-of-options", url, "+refs/heads/main:refs/heads/main",
    ]  # fmt: skip
    assert ls_remote.trace_dir == real_root / ".tmp"
    assert fetch.watch is not None
    assert tail(calls[0]) == ["init", "--quiet", "--bare", "--template=", str(fresh)]
    assert git_dir(calls[3]) == fresh
    assert tail(calls[3]) == [
        "for-each-ref",
        "--format=%(objectname) %(objecttype) %(refname)",
        "refs/brain/synced",
        "refs/brain/history/",
    ]
    assert tail(calls[4]) == ["init", "--quiet", "--bare", "--template=", str(quarantine)]
    assert tail(by_name["count-objects"]) == ["count-objects", "-v"]
    index = tail(by_name["index-pack"])
    assert index[:5] == ["index-pack", "--strict", "--fsck-objects", "--rev-index", "-o"]
    rev = tail(by_name["rev-list"])
    assert rev == [
        "rev-list",
        "--objects",
        "--missing=error",
        "--quiet",
        "--end-of-options",
        ids[0],
    ]
    update = by_name["update-ref"]
    assert tail(update) == ["update-ref", "--stdin"]
    assert git_dir(update) == fresh
    assert update.stdin == f"start\ncreate refs/heads/main {ids[0]}\nprepare\ncommit\n".encode()
    # The mirror's config holds no URL; nothing was written to the worker's home.
    config = (folder / "r1.git" / "config").read_text()
    assert "git.test" not in config
    assert "url" not in config
    assert sorted(p.name for p in polluted.iterdir()) == [".gitconfig"]
    assert not Path("/tmp/never").exists()


async def test_read_arguments(tmp_path: Path) -> None:
    from brain.testing.fake_git import local_mirrors

    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}, {b"a": b"2"}])
    root = tmp_path / "m"
    root.mkdir()
    real_root = Path(os.path.realpath(root))
    runner = RecordingRunner()
    url = "https://git.test/org/repo.git"
    store = local_mirrors(SOURCE, root, {url: repo}, runner=runner)
    await store.sync("r1", url, branches=["main"])
    mirror = await store.open("r1")
    assert mirror is not None
    (entry_,) = await mirror.tree(ids[1])
    runner.calls.clear()
    await mirror.head("main")
    await mirror.has_commit(ids[0])
    await mirror.commit(ids[0])
    await mirror.tree(ids[0])
    await mirror.changes(ids[0], ids[1])
    await mirror.blob(entry_.sha, max_bytes=10)
    await mirror.read_path(ids[1], b"a", max_bytes=10)
    path = real_root / str(SOURCE) / "r1.git"
    tails = []
    for call in runner.calls:
        assert dict(call.env) == environment(real_root)
        assert list(call.argv[1:23]) == hardening(real_root, path)
        assert call.argv[23] == f"--git-dir={path}"
        tails.append(tail(call))
    a, b, blob = ids[0], ids[1], entry_.sha
    eoo = "--end-of-options"
    assert tails == [
        ["for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/"],
        ["cat-file", "-t", eoo, a],
        ["cat-file", "-t", eoo, a],
        ["cat-file", "commit", eoo, a],
        ["cat-file", "-t", eoo, a],
        ["ls-tree", "-r", "-z", "-l", "--full-tree", eoo, a],
        ["cat-file", "-t", eoo, a],
        ["cat-file", "-t", eoo, b],
        ["diff-tree", "-r", "-z", "-M", "--raw", "--no-abbrev", "--no-commit-id", "--no-ext-diff",
         "--no-textconv", eoo, a, b],
        ["cat-file", "-t", eoo, blob],
        ["cat-file", "-s", eoo, blob],
        ["cat-file", "blob", eoo, blob],
        ["cat-file", "-t", eoo, b],
        ["ls-tree", "-z", "-l", "--full-tree", eoo, b, "--", b"a"],
        ["cat-file", "-t", eoo, blob],
        ["cat-file", "-s", eoo, blob],
        ["cat-file", "blob", eoo, blob],
    ]  # fmt: skip


async def test_trace_keeps_nested_events(tmp_path: Path) -> None:
    """The trace is not cut at Git's default nesting of 2 regions: newer Git (2.5x) writes the
    fetch's ``negotiated-version`` event inside ``fetch-one`` and ``remote_refs``, which the default
    would drop. Every traced call here holds an event nested deeper than 2."""
    from brain.testing.fake_git import local_mirrors

    repo = tmp_path / "repo.git"
    await make_repository(repo, [{b"a": b"1"}])
    traces: dict[str, bytes] = {}
    inner = ProcessRunner(4)

    async def keep(call: GitCall) -> GitResult:
        result = await inner.run(call)
        if call.trace_dir is not None:
            traces[subcommand(call)] = result.trace or b""
        return result

    url = "https://git.test/org/repo.git"
    (tmp_path / "m").mkdir()
    store = local_mirrors(SOURCE, tmp_path / "m", {url: repo}, runner=RecordingRunner(answer=keep))
    await store.sync("r1", url, branches=["main"])
    assert sorted(traces) == ["fetch", "ls-remote"]
    events = [json.loads(line) for line in traces["fetch"].splitlines()]
    assert max(event.get("nesting", 0) for event in events) > 2


async def test_hooks_never_run(ca: trustme.CA, tmp_path: Path) -> None:  # noqa: F811
    served = tmp_path / "served"
    served.mkdir()
    repo = served / "repo.git"
    await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "m"
    root.mkdir()
    markers = tmp_path / "markers"
    markers.mkdir()
    with git_server(served, tls=server_tls(ca)) as server:
        rig = pinned(root, allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path))
        url = server.url(HOST, "repo.git")
        await rig.store.sync("r1", url, branches=["main"])
        hooks = root / str(SOURCE) / "r1.git" / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("reference-transaction", "post-update", "pre-receive", "post-checkout"):
            hook = hooks / name
            hook.write_text(f"#!/bin/sh\ntouch {markers}/{name}\n")
            hook.chmod(stat.S_IRWXU)
        await add_commits(repo, [{b"b": b"2"}])
        heads = await rig.store.sync("r1", url, branches=["main"])
        assert heads["main"] is not None
        await rig.store.remove("r1")
    assert list(markers.iterdir()) == []


async def test_submodule_url_never_contacted(ca: trustme.CA, tmp_path: Path) -> None:  # noqa: F811
    served = tmp_path / "served"
    served.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    await make_repository(elsewhere / "sub.git", [{b"s": b"1"}])
    with git_server(elsewhere, tls=server_tls(ca, "127.0.0.1")) as other:
        modules = (
            f'[submodule "sub"]\n\tpath = sub\n\turl = https://127.0.0.1:{other.port}/sub.git\n'
        )
        ids = await make_repository(
            served / "repo.git", [{b".gitmodules": modules.encode(), b"sub": Submodule("c" * 40)}]
        )
        with git_server(served, tls=server_tls(ca)) as server:
            root = tmp_path / "m"
            root.mkdir()
            rig = pinned(root, allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path))
            heads = await rig.store.sync("r1", server.url(HOST, "repo.git"), branches=["main"])
            assert heads == {"main": ids[0]}
            paths = {seen.path.split("?")[0] for seen in server.requests}
            assert paths <= {"/repo.git/info/refs", "/repo.git/git-upload-pack"}
        assert other.requests == []
