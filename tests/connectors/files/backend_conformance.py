"""The backend conformance suite (``docs/work/M04-6.md`` criterion 3; D7).

Every property a ``ShareBackend`` keeps, one test each, over a :class:`ShareUnderTest` that a
backend's own test module supplies as the ``share`` fixture of a subclass of
:class:`BackendConformance` (``test_local_backend.py`` for the local directory; M04-10 adds its
SMB fixture and runs this module unchanged). A fixture tree is built through :class:`ShareWriter`;
everything is synthetic.

``access`` (``docs/work/M04-7.md`` criterion 3): the nodes from ``/`` to the file in order with
the facts observed, the ACL bytes as set, no symbolic link followed at any segment, ``file_id``,
hard link and kind refused, a missing segment, an oversized attribute and released handles.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol

import anyio
import pytest

from brain.connectors.files import backend as seam
from brain.connectors.files.backend import (
    BackendError,
    Entry,
    ItemAccess,
    NodeAccess,
    NtItemAccess,
    NtNodeAccess,
    ShareBackend,
    TooLarge,
    Unreadable,
    Vanished,
)

CONTENT = b"synthetic conformance content"
OUTSIDE_LOOKUP = "LEAK-CANARY-OUT-0"  # the canary file's name beside the root (``support``)


class ShareWriter(Protocol):
    """Builds a fixture tree inside the share (paths relative to the root, ``/``-separated)."""

    def file(self, path: str, data: bytes) -> None: ...
    def directory(self, path: str) -> None: ...
    def symlink(self, path: str, target: str) -> None: ...
    def fifo(self, path: str) -> None: ...
    def hard_link(self, path: str, existing: str) -> None: ...
    def rename(self, old: str, new: str) -> None: ...
    def chmod(self, path: str, mode: int) -> None: ...
    def set_acl(self, path: str, value: bytes) -> None: ...
    def chown(self, path: str, uid: int, gid: int) -> None: ...


# The facts ``access`` reports for a node: (kind, uid, gid, mode, ctime_ns).
Facts = tuple[str, int, int, int, int]


@dataclass(frozen=True, kw_only=True)
class ShareUnderTest:
    """What every backend supplies (``docs/work/M04-20.md`` decision 15).

    The last three fields record what an SMB server reports less of (decision 15's widening, each
    named in the M04-20 pull request): whether a symbolic link is listed at all, the kinds a FIFO
    may be listed as, and the errors reading or describing a FIFO may give. No containment
    assertion depends on them: a canary never appears and nothing outside the root is returned.
    """

    writer: ShareWriter
    open: Callable[[], AbstractAsyncContextManager[ShareBackend]]
    handles: Callable[[], int]  # handles the test process holds now
    outside_dir: str  # a symlink target outside the root
    outside_file: str  # a symlink target outside the root holding a canary
    canary: bytes
    escape_dir: str  # ``../``-relative from the root to a directory outside it
    escape_file: str  # ``../``-relative from the root to the canary file outside it
    escape_file_id: int  # the canary file's id
    can_deny: bool  # whether ``chmod`` can make a file unreadable to the backend
    # ``root_access``: a node's identity, and the identities expected from the top to the root
    node_key: Callable[[NodeAccess | NtNodeAccess], object]
    root_chain: Callable[[], tuple[object, ...]]
    operations: Callable[[], int]  # requests (SMB) or system calls (local) made so far
    # What stays of a ``node_key`` above the root when other processes make files there
    above_key: Callable[[Any], object] = lambda key: key
    links_listed: bool = True
    fifo_kinds: frozenset[str] = frozenset({"special"})
    fifo_refusals: tuple[type[BackendError], ...] = (Vanished,)


@dataclass(frozen=True, kw_only=True)
class PosixShare(ShareUnderTest):
    """The POSIX-only fields (``AccessConformance``)."""

    can_chown: bool  # whether the writer can give a file another owner
    facts: Callable[[str], Facts]  # a node's facts by its path from the root ("" for the root)
    above: Callable[[], tuple[Facts, ...]]  # the facts of ``/`` and every directory above the root
    oversize: Callable[[pytest.MonkeyPatch], None]  # makes the next attribute read 65537 bytes
    acl: Callable[[int], bytes]  # a valid access ACL value granting a named group ``r``


def posix(access: ItemAccess | NtItemAccess) -> ItemAccess:
    """The local backend's ``access`` result; an NT result here is a failure."""
    assert type(access) is ItemAccess
    return access


async def _entries(share: ShareUnderTest, path: tuple[str, ...] = ()) -> dict[str, Entry]:
    async with share.open() as backend:
        return {e.name: e for e in await backend.list_directory(path)}


async def _threads_ended() -> None:
    """Wait for the threads of cancelled calls: one of them may open a descriptor after the count
    was already back. The loop, which is this test's own, takes no thread afterwards."""
    await asyncio.get_running_loop().shutdown_default_executor()


class BackendConformance:
    @pytest.fixture
    def share(self) -> ShareUnderTest:
        raise NotImplementedError("a backend's test module supplies the share")

    async def test_lists_every_kind_without_following(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        share.writer.directory("d")
        share.writer.symlink("l", share.outside_dir)
        share.writer.fifo("p")
        entries = await _entries(share)
        kinds = {n: e.kind for n, e in entries.items()}
        assert kinds.pop("f") == "file"
        assert kinds.pop("d") == "directory"
        assert kinds.pop("p") in share.fifo_kinds
        if share.links_listed:
            assert kinds.pop("l") in ("symlink", "special")
        assert kinds == {}
        assert entries["f"].size == len(CONTENT)
        assert entries["f"].links == 1
        assert all(e.same_volume for e in entries.values())
        assert all(0 <= e.file_id <= seam.MAX_FILE_ID for e in entries.values())

    async def test_never_lists_through_a_symlink(self, share: ShareUnderTest) -> None:
        share.writer.directory("inside")
        share.writer.symlink("out", share.outside_dir)
        share.writer.symlink("in", "inside")
        async with share.open() as backend:
            for name in ("out", "in"):
                with pytest.raises(Vanished):
                    await backend.list_directory((name,))

    @pytest.mark.parametrize("name", ["..", ".", "", "a/b", "a\x00", "x" * 256, "\ud800"])
    async def test_refuses_a_name_that_is_not_one_component(
        self, share: ShareUnderTest, name: str
    ) -> None:
        share.writer.directory("a")
        share.writer.file("a/b", CONTENT)
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.list_directory((name,))
            with pytest.raises(Vanished):
                await backend.read_file((name, "secret"), 1, 100)

    async def test_a_name_holding_a_slash_never_reaches_another_directory(
        self, share: ShareUnderTest
    ) -> None:
        """Each name is exactly one component: the slash forms below would otherwise resolve
        (``a/f`` and ``a/sub`` exist, ``../`` leads to the canary beside the root)."""
        share.writer.directory("a")
        share.writer.directory("a/sub")
        share.writer.file("a/f", CONTENT)
        inner = await _entries(share, ("a",))
        file_id = inner["f"].file_id
        async with share.open() as backend:
            assert (await backend.read_file(("a", "f"), file_id, 1000)).content == CONTENT
            assert await backend.list_directory(("a", "sub")) == ()
            reads = (
                (("a/f",), file_id),
                ((share.escape_file,), share.escape_file_id),
                (("a", "../f"), file_id),
            )
            for path, wanted in reads:
                with pytest.raises(Vanished) as raised:
                    await backend.read_file(path, wanted, 1000)
                assert share.canary.decode() not in repr(raised.value.args)
            for listed in (("a/sub",), (share.escape_dir,), ("a", "../a")):
                with pytest.raises(Vanished):
                    await backend.list_directory(listed)

    async def test_never_reads_a_symlink(self, share: ShareUnderTest) -> None:
        share.writer.file("target", CONTENT)
        share.writer.symlink("inner", "target")
        share.writer.symlink("outer", share.outside_file)
        entries = await _entries(share)
        assert ("inner" in entries) is share.links_listed
        async with share.open() as backend:
            for name in ("inner", "outer"):
                listed = entries[name].file_id if name in entries else share.escape_file_id
                for file_id in (listed, entries["target"].file_id):
                    with pytest.raises(Vanished):
                        await backend.read_file((name,), file_id, 1000)

    async def test_never_reads_through_a_directory_symlink(self, share: ShareUnderTest) -> None:
        share.writer.directory("real")
        share.writer.file("real/f", CONTENT)
        share.writer.symlink("alias", "real")
        share.writer.symlink("away", share.outside_dir)
        file_id = (await _entries(share, ("real",)))["f"].file_id
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.read_file(("alias", "f"), file_id, 1000)
            with pytest.raises(Vanished):
                await backend.read_file(("away", "secret"), file_id, 1000)

    async def test_never_reads_a_fifo(self, share: ShareUnderTest) -> None:
        """Refused at once, with no content. The local backend never opens it for reading; an SMB
        server may report it as a plain file, so there the read open is the server's to refuse
        (``docs/work/M04-20.md``, amendment of 2026-12-22)."""
        share.writer.fifo("p")
        file_id = (await _entries(share))["p"].file_id
        async with share.open() as backend:
            with anyio.fail_after(5), pytest.raises(share.fifo_refusals):
                await backend.read_file(("p",), file_id, 1000)

    async def test_never_reads_a_directory(self, share: ShareUnderTest) -> None:
        share.writer.directory("d")
        file_id = (await _entries(share))["d"].file_id
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.read_file(("d",), file_id, 1000)

    async def test_checks_the_file_id_on_the_opened_file(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        file_id = (await _entries(share))["f"].file_id
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.read_file(("f",), file_id + 1, 1000)
            read = await backend.read_file(("f",), file_id, 1000)
        assert read.content == CONTENT
        assert read.entry.file_id == file_id
        assert read.entry.kind == "file"
        assert read.entry.same_volume

    async def test_refuses_a_file_with_another_link(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        share.writer.hard_link("g", "f")
        entries = await _entries(share)
        assert entries["f"].links == 2
        async with share.open() as backend:
            for name in ("f", "g"):
                with pytest.raises(Vanished):
                    await backend.read_file((name,), entries[name].file_id, 1000)

    async def test_reads_at_most_max_bytes(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        file_id = (await _entries(share))["f"].file_id
        async with share.open() as backend:
            read = await backend.read_file(("f",), file_id, len(CONTENT))
            assert read.content == CONTENT
            with pytest.raises(TooLarge):
                await backend.read_file(("f",), file_id, len(CONTENT) - 1)

    async def test_a_missing_file_is_vanished(self, share: ShareUnderTest) -> None:
        share.writer.directory("d")
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.read_file(("missing",), 1, 1000)
            with pytest.raises(Vanished):
                await backend.read_file(("d", "missing"), 1, 1000)
            with pytest.raises(Vanished) as raised:
                await backend.list_directory(("missing",))
        # Backend errors carry no text, no arguments and no chain (an OSError holds a name).
        assert raised.value.args == ()
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None

    async def test_a_rename_keeps_the_id(self, share: ShareUnderTest) -> None:
        share.writer.file("old", CONTENT)
        file_id = (await _entries(share))["old"].file_id
        share.writer.rename("old", "new")
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.read_file(("old",), file_id, 1000)
            assert (await backend.read_file(("new",), file_id, 1000)).content == CONTENT

    async def test_an_unreadable_file_is_unreadable(self, share: ShareUnderTest) -> None:
        if not share.can_deny:
            pytest.skip("the backend's account can read every file here (a privileged account)")
        share.writer.file("f", CONTENT)
        share.writer.chmod("f", 0)
        file_id = (await _entries(share))["f"].file_id
        async with share.open() as backend:
            with pytest.raises(Unreadable):
                await backend.read_file(("f",), file_id, 1000)

    async def test_a_directory_over_the_entry_limit_is_too_large(
        self, share: ShareUnderTest, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(seam, "MAX_DIRECTORY_ENTRIES", 3)
        share.writer.directory("ok")
        share.writer.directory("big")
        for index in range(3):
            share.writer.file(f"ok/{index}", CONTENT)
            share.writer.file(f"big/{index}", CONTENT)
        share.writer.file("big/3", CONTENT)
        async with share.open() as backend:
            assert len(await backend.list_directory(("ok",))) == 3
            with pytest.raises(TooLarge):
                await backend.list_directory(("big",))

    async def test_releases_every_handle(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        share.writer.symlink("l", "f")
        file_id = (await _entries(share))["f"].file_id
        before = share.handles()
        async with share.open() as backend:
            await backend.list_directory(())
            await backend.read_file(("f",), file_id, 1000)
            for path, wanted in ((("l",), file_id), (("f",), file_id + 1), (("x",), 1)):
                with pytest.raises(Vanished):
                    await backend.read_file(path, wanted, 1000)
            with pytest.raises(TooLarge):
                await backend.read_file(("f",), file_id, 1)
        assert share.handles() == before

    async def test_has_a_clock(self, share: ShareUnderTest) -> None:
        async with share.open() as backend:
            assert type(await backend.now_ns()) is int
            assert type(backend.clock_margin_ns) is int
            assert backend.clock_margin_ns >= 0

    async def test_access_never_follows_a_symlink(self, share: ShareUnderTest) -> None:
        share.writer.directory("real")
        share.writer.file("real/f", CONTENT)
        share.writer.file("target", CONTENT)
        share.writer.symlink("alias", "real")
        share.writer.symlink("away", share.outside_dir)
        share.writer.symlink("inner", "target")
        share.writer.symlink("outer", share.outside_file)
        inner_id = (await _entries(share, ("real",)))["f"].file_id
        target_id = (await _entries(share))["target"].file_id
        async with share.open() as backend:
            for path, wanted in (
                (("alias", "f"), inner_id),
                (("away", "secret"), inner_id),
                (("inner",), target_id),
                (("outer",), share.escape_file_id),
                ((share.escape_file,), share.escape_file_id),
                (("real", "..", "target"), target_id),
            ):
                with pytest.raises(Vanished) as raised:
                    await backend.access(path, wanted)
                assert raised.value.args == ()

    async def test_access_checks_id_links_and_kind(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        share.writer.file("g", CONTENT)
        share.writer.hard_link("h", "g")
        share.writer.fifo("p")
        share.writer.directory("d")
        entries = await _entries(share)
        async with share.open() as backend:
            with pytest.raises(Vanished):
                await backend.access(("f",), entries["f"].file_id + 1)
            for name in ("g", "h", "d"):
                with pytest.raises(Vanished):
                    await backend.access((name,), entries[name].file_id)
            if entries["p"].kind == "file":  # a server that reports the FIFO as a plain file
                fifo = await backend.access(("p",), entries["p"].file_id)
                assert fifo.nodes[-1].kind == "file"
            else:
                with pytest.raises(Vanished):
                    await backend.access(("p",), entries["p"].file_id)
            with pytest.raises(Vanished):
                await backend.access((), entries["f"].file_id)
            assert (await backend.access(("f",), entries["f"].file_id)).nodes[-1].kind == "file"

    async def test_access_of_a_missing_segment_is_vanished(self, share: ShareUnderTest) -> None:
        share.writer.directory("d")
        async with share.open() as backend:
            for path in (("missing",), ("d", "missing"), ("missing", "f")):
                with pytest.raises(Vanished):
                    await backend.access(path, 1)

    async def test_access_releases_every_handle(self, share: ShareUnderTest) -> None:
        share.writer.directory("d")
        share.writer.file("d/f", CONTENT)
        share.writer.symlink("l", "d")
        file_id = (await _entries(share, ("d",)))["f"].file_id
        before = share.handles()
        async with share.open() as backend:
            await backend.access(("d", "f"), file_id)
            for path, wanted in ((("l", "f"), file_id), (("d", "f"), file_id + 1), (("x",), 1)):
                with pytest.raises(Vanished):
                    await backend.access(path, wanted)
        assert share.handles() == before

    async def test_access_releases_every_handle_on_cancellation(
        self, share: ShareUnderTest
    ) -> None:
        share.writer.directory("d")
        share.writer.file("d/f", CONTENT)
        file_id = (await _entries(share, ("d",)))["f"].file_id
        before = share.handles()
        for delay in (0, 0.0005, 0.001, 0.005):
            with anyio.move_on_after(delay):
                async with share.open() as backend:
                    await backend.access(("d", "f"), file_id)
        await _threads_ended()
        with anyio.fail_after(5):
            while share.handles() != before:  # a worker thread may still be finishing
                await anyio.sleep(0.01)
        assert share.handles() == before

    # ``root_access`` and ``stat_path`` (``docs/work/M04-20.md`` criterion 6).

    async def test_root_access_reports_the_directories_down_to_the_root(
        self, share: ShareUnderTest
    ) -> None:
        async with share.open() as backend:
            nodes = (await backend.root_access()).nodes
        assert nodes
        assert all(n.kind == "directory" for n in nodes)
        found, chain = [share.node_key(n) for n in nodes], share.root_chain()
        assert found[-1] == chain[-1]  # the root itself, its change time included
        assert [share.above_key(k) for k in found] == [share.above_key(k) for k in chain]

    async def test_root_access_releases_every_handle(self, share: ShareUnderTest) -> None:
        before = share.handles()
        async with share.open() as backend:
            await backend.root_access()
        assert share.handles() == before
        for delay in (0, 0.0005, 0.001, 0.005):
            with anyio.move_on_after(delay):
                async with share.open() as backend:
                    await backend.root_access()
        await _threads_ended()
        with anyio.fail_after(5):
            while share.handles() != before:  # a worker thread may still be finishing
                await anyio.sleep(0.01)

    async def test_stat_path_gives_the_listed_entry(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        share.writer.directory("d")
        share.writer.file("d/g", CONTENT * 2)
        share.writer.symlink("l", share.outside_dir)
        share.writer.symlink("k", "f")
        share.writer.fifo("p")
        top = await _entries(share)
        inner = await _entries(share, ("d",))
        async with share.open() as backend:
            for name in ("f", "d", "l", "k", "p"):
                if name in top:
                    assert await backend.stat_path((name,)) == top[name]
                else:
                    assert not share.links_listed
                    with pytest.raises(Vanished):
                        await backend.stat_path((name,))
            assert await backend.stat_path(("d", "g")) == inner["g"]

    async def test_stat_path_refuses_what_it_cannot_reach(self, share: ShareUnderTest) -> None:
        share.writer.file("f", CONTENT)
        share.writer.directory("d")
        share.writer.file("d/g", CONTENT)
        share.writer.symlink("alias", "d")
        share.writer.symlink("away", share.outside_dir)
        async with share.open() as backend:
            for path in (
                (),
                ("missing",),
                ("missing", "g"),
                ("f", "g"),
                ("alias", "g"),
                ("away", OUTSIDE_LOOKUP),
                (share.escape_file,),
            ):
                with pytest.raises(Vanished) as raised:
                    await backend.stat_path(path)
                assert raised.value.args == ()

    @pytest.mark.parametrize(
        "path", [("..",), ("d", ".."), ("d/g",), ("a\x00",), (".",), ("",), ("d", "..", "f")]
    )
    async def test_stat_path_refuses_a_name_without_asking(
        self, share: ShareUnderTest, path: tuple[str, ...]
    ) -> None:
        share.writer.directory("d")
        share.writer.file("d/g", CONTENT)
        async with share.open() as backend:
            before = share.operations()
            with pytest.raises(Vanished):
                await backend.stat_path(path)
            assert share.operations() == before

    async def test_stat_path_of_an_unsearchable_directory(self, share: ShareUnderTest) -> None:
        if not share.can_deny:
            pytest.skip("the backend's account can search every directory here")
        share.writer.directory("d")
        share.writer.file("d/g", CONTENT)
        share.writer.chmod("d", 0)
        try:
            async with share.open() as backend:
                with pytest.raises(Unreadable):
                    await backend.stat_path(("d", "g"))
        finally:
            share.writer.chmod("d", 0o755)

    async def test_stat_path_releases_every_handle(self, share: ShareUnderTest) -> None:
        share.writer.directory("d")
        share.writer.file("d/g", CONTENT)
        share.writer.symlink("l", "d")
        before = share.handles()
        async with share.open() as backend:
            await backend.stat_path(("d", "g"))
            for path in (("l", "g"), ("x", "g"), ("d", "x")):
                with pytest.raises(Vanished):
                    await backend.stat_path(path)
        assert share.handles() == before


def facts_of(node: NodeAccess | NtNodeAccess) -> Facts:
    assert type(node) is NodeAccess
    return (node.kind, node.uid, node.gid, node.mode, node.ctime_ns)


class AccessConformance(BackendConformance):
    """The properties of ``ShareBackend.access`` (``docs/work/M04-7.md`` criterion 3)."""

    async def test_access_reports_every_node_in_order(self, share: PosixShare) -> None:
        share.writer.directory("a")
        share.writer.directory("a/b")
        share.writer.file("a/b/f", CONTENT)
        share.writer.chmod("a", 0o751)
        share.writer.chmod("a/b/f", 0o640)
        file_id = (await _entries(share, ("a", "b")))["f"].file_id
        async with share.open() as backend:
            access = posix(await backend.access(("a", "b", "f"), file_id))
        found = [facts_of(n) for n in access.nodes]
        above = share.above()
        # Other processes write in the directories above the root (``/tmp``), which moves their
        # change times and no other fact (``docs/work/M04-23.md`` decision 5).
        assert [f[:-1] for f in found[:-4]] == [f[:-1] for f in above]
        assert found[-4:] == [share.facts(p) for p in ("", "a", "a/b", "a/b/f")]
        assert access.nodes[0].kind == "directory"
        assert access.nodes[-1].kind == "file"
        assert access.nodes[-1].mode == 0o640
        assert access.nodes[-3].mode == 0o751
        assert all(type(n.mount_id) is int for n in access.nodes)
        assert all(not n.other_mechanism for n in access.nodes)

    async def test_access_reports_a_new_owner(self, share: PosixShare) -> None:
        if not share.can_chown:
            pytest.skip("the writer cannot give a file another owner (needs root)")
        share.writer.file("f", CONTENT)
        share.writer.chown("f", 4242, 4243)
        file_id = (await _entries(share))["f"].file_id
        async with share.open() as backend:
            access = posix(await backend.access(("f",), file_id))
        assert (access.nodes[-1].uid, access.nodes[-1].gid) == (4242, 4243)

    async def test_access_returns_the_acl_bytes(self, share: PosixShare) -> None:
        share.writer.directory("d")
        share.writer.file("d/f", CONTENT)
        value = share.acl(5001)
        share.writer.set_acl("d/f", value)
        file_id = (await _entries(share, ("d",)))["f"].file_id
        async with share.open() as backend:
            access = posix(await backend.access(("d", "f"), file_id))
        assert access.nodes[-1].acl == value
        assert access.nodes[-2].acl is None

    async def test_access_refuses_an_oversized_attribute(
        self, share: PosixShare, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        share.writer.file("f", CONTENT)
        file_id = (await _entries(share))["f"].file_id
        share.oversize(monkeypatch)
        async with share.open() as backend:
            with pytest.raises(TooLarge):
                await backend.access(("f",), file_id)
