"""The backend conformance suite (``docs/work/M04-6.md`` criterion 3; D7).

Every property a ``ShareBackend`` keeps, one test each, over a :class:`ShareUnderTest` that a
backend's own test module supplies as the ``share`` fixture of a subclass of
:class:`BackendConformance` (``test_local_backend.py`` for the local directory; M04-10 adds its
SMB fixture and runs this module unchanged). A fixture tree is built through :class:`ShareWriter`;
everything is synthetic.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

import anyio
import pytest

from brain.connectors.files import backend as seam
from brain.connectors.files.backend import (
    Entry,
    ShareBackend,
    TooLarge,
    Unreadable,
    Vanished,
)

CONTENT = b"synthetic conformance content"


class ShareWriter(Protocol):
    """Builds a fixture tree inside the share (paths relative to the root, ``/``-separated)."""

    def file(self, path: str, data: bytes) -> None: ...
    def directory(self, path: str) -> None: ...
    def symlink(self, path: str, target: str) -> None: ...
    def fifo(self, path: str) -> None: ...
    def hard_link(self, path: str, existing: str) -> None: ...
    def rename(self, old: str, new: str) -> None: ...
    def chmod(self, path: str, mode: int) -> None: ...


@dataclass(frozen=True)
class ShareUnderTest:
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


async def _entries(share: ShareUnderTest, path: tuple[str, ...] = ()) -> dict[str, Entry]:
    async with share.open() as backend:
        return {e.name: e for e in await backend.list_directory(path)}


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
        assert {n: e.kind for n, e in entries.items()} == {
            "f": "file",
            "d": "directory",
            "l": "symlink",
            "p": "special",
        }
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
        async with share.open() as backend:
            for name in ("inner", "outer"):
                for file_id in (entries[name].file_id, entries["target"].file_id):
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

    async def test_never_opens_a_fifo_for_reading(self, share: ShareUnderTest) -> None:
        share.writer.fifo("p")
        file_id = (await _entries(share))["p"].file_id
        async with share.open() as backend:
            with anyio.fail_after(5), pytest.raises(Vanished):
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
