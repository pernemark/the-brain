"""The pinned connection (M05-7 criterion 6): real ``git`` against loopback servers.

The URL host ``git.test`` is answered only by the fake resolver behind ``Fetcher.pin``; the
system resolver could never answer a ``.test`` name. The second server is named by its address
literal (``127.0.0.1``, with a certificate for it), which needs no resolution, so a redirect or
alternate that Git followed would reach it and be recorded.
"""

from __future__ import annotations

import shutil
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme

from brain.core.connector_errors import FetchFailed, FetchRefused, MirrorFailed
from brain.testing.fake_git import add_commits, make_repository
from tests.core.git_servers import Behaviour, git_server, run_git
from tests.core.git_support import (
    HOST,
    RecordingRunner,
    ca,  # noqa: F401
    ca_file,
    entry,
    files_under,
    git,  # noqa: F401
    pinned,
    server_tls,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]


async def _served(tmp_path: Path) -> tuple[Path, list[str]]:
    served = tmp_path / "served"
    served.mkdir()
    ids = await make_repository(served / "repo.git", [{b"a": b"1"}, {b"b": b"2"}])
    return served, ids


def _snapshot(mirror: Path) -> dict[str, bytes]:
    return {str(p.relative_to(mirror)): p.read_bytes() for p in files_under(mirror)}


async def test_clone_through_pin_only(ca: trustme.CA, tmp_path: Path) -> None:  # noqa: F811
    served, ids = await _served(tmp_path)
    with git_server(served, tls=server_tls(ca)) as server:
        rig = pinned(
            tmp_path / "m", allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path)
        )
        (tmp_path / "m").mkdir()
        url = server.url(HOST, "repo.git")
        assert await rig.store.sync("r1", url, branches=["main"]) == {"main": ids[1]}
        assert {seen.host for seen in server.requests} == {f"{HOST}:{server.port}"}
        assert rig.resolver.calls == [(HOST, server.port)]
        mirror = await rig.store.open("r1")
        assert mirror is not None
        assert await mirror.head("main") == ids[1]


async def test_redirect_not_followed(ca: trustme.CA, tmp_path: Path) -> None:  # noqa: F811
    served, _ = await _served(tmp_path)
    with git_server(served, tls=server_tls(ca, "127.0.0.1")) as other:
        target = f"https://127.0.0.1:{other.port}/repo.git/info/refs?service=git-upload-pack"
        behaviour = Behaviour(redirect=target)
        with git_server(served, tls=server_tls(ca), behaviour=behaviour) as server:
            rig = pinned(
                tmp_path / "m", allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path)
            )
            (tmp_path / "m").mkdir()
            with pytest.raises((MirrorFailed, FetchFailed)):
                await rig.store.sync("r1", server.url(HOST, "repo.git"), branches=["main"])
            assert server.requests
        assert other.requests == []
    assert not (tmp_path / "m" / str(rig.store.source_id) / "r1.git").exists()


async def test_alternates_not_followed(ca: trustme.CA, tmp_path: Path) -> None:  # noqa: F811
    served, _ = await _served(tmp_path)
    repo = served / "repo.git"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with git_server(elsewhere, tls=server_tls(ca, "127.0.0.1")) as other:
        behaviour = Behaviour()
        with git_server(served, tls=server_tls(ca), behaviour=behaviour) as server:
            rig = pinned(
                tmp_path / "m", allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path)
            )
            (tmp_path / "m").mkdir()
            url = server.url(HOST, "repo.git")
            await rig.store.sync("r1", url, branches=["main"])
            mirror = tmp_path / "m" / str(rig.store.source_id) / "r1.git"
            before = _snapshot(mirror)
            # The server turns dumb, with new history whose objects it says live elsewhere: the
            # new loose objects exist only in the second server's copy (named by an address
            # literal, so no pin covers it).
            old = set(files_under(repo / "objects"))
            await add_commits(repo, [{b"c": b"3"}])
            run_git("update-server-info", cwd=repo)
            shutil.copytree(repo, elsewhere / "repo.git")
            for path in set(files_under(repo / "objects")) - old:
                if path.parent.name != "info":
                    path.unlink()
            alternates = repo / "objects" / "info" / "http-alternates"
            alternates.write_text(f"https://127.0.0.1:{other.port}/repo.git/objects\n")
            behaviour.mode = "dumb"
            with pytest.raises(MirrorFailed) as info:
                await rig.store.sync("r1", url, branches=["main"])
            assert info.value.reason == "integrity"  # refused at the listing (step 1)
            assert _snapshot(mirror) == before
            # The listing answered smart and only the fetch dumb: the walker runs, and still
            # never follows the alternates (the objects are missing, so Git itself fails).
            behaviour.mode = "smart_then_dumb"
            server.info_refs = 0
            with pytest.raises(MirrorFailed) as info:
                await rig.store.sync("r1", url, branches=["main"])
            assert info.value.reason in ("git", "integrity")
            assert server.info_refs >= 2  # the fetch ran, and was answered dumb
            assert _snapshot(mirror) == before
        assert other.requests == []


async def test_internal_refused_without_entry(tmp_path: Path) -> None:
    runner = RecordingRunner()
    rig = pinned(tmp_path, runner=runner)
    with pytest.raises(FetchRefused) as info:
        await rig.store.sync("r1", "https://git.test:8443/org/repo.git", branches=["main"])
    assert info.value.reason in ("address", "port")
    with pytest.raises(FetchRefused) as info:
        await rig.store.sync("r1", "https://git.test/org/repo.git", branches=["main"])
    assert info.value.reason == "address"
    assert runner.calls == []
    assert list(tmp_path.iterdir()) == []


async def test_tls_name_checked(ca: trustme.CA, tmp_path: Path) -> None:  # noqa: F811
    served, ids = await _served(tmp_path)
    trusted = ca_file(ca, tmp_path)
    with git_server(served, tls=server_tls(ca, "other.test")) as server:
        rig = pinned(tmp_path / "a", allow=[entry(HOST, server.port)], ca_path=trusted)
        (tmp_path / "a").mkdir()
        with pytest.raises(FetchFailed) as info:
            await rig.store.sync("r1", server.url(HOST, "repo.git"), branches=["main"])
        assert info.value.reason == "tls"
    with git_server(served, tls=server_tls(ca)) as server:
        # The right name, but the test CA is not trusted without fetch_ca_file.
        rig = pinned(tmp_path / "b", allow=[entry(HOST, server.port)])
        (tmp_path / "b").mkdir()
        with pytest.raises(FetchFailed) as info:
            await rig.store.sync("r1", server.url(HOST, "repo.git"), branches=["main"])
        assert info.value.reason == "tls"
        rig = pinned(tmp_path / "c", allow=[entry(HOST, server.port)], ca_path=trusted)
        (tmp_path / "c").mkdir()
        heads = await rig.store.sync("r1", server.url(HOST, "repo.git"), branches=["main"])
        assert heads == {"main": ids[1]}


@pytest.fixture
def proxy() -> Iterator[tuple[int, list[object]]]:
    """A listening loopback 'proxy' that records every connection it accepts."""
    seen: list[object] = []
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(0.2)
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                connection, address = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            seen.append(address)
            connection.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], seen
    finally:
        stop.set()
        thread.join(2)
        listener.close()


async def test_proxy_ignored(
    ca: trustme.CA,  # noqa: F811
    tmp_path: Path,
    proxy: tuple[int, list[object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, seen = proxy
    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.setenv(name, f"http://127.0.0.1:{port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    served, ids = await _served(tmp_path)
    with git_server(served, tls=server_tls(ca)) as server:
        rig = pinned(
            tmp_path / "m", allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path)
        )
        (tmp_path / "m").mkdir()
        heads = await rig.store.sync("r1", server.url(HOST, "repo.git"), branches=["main"])
        assert heads == {"main": ids[1]}
        assert server.requests
    assert seen == []
