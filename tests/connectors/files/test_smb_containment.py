"""SMB containment against the stand-in, beyond the general conformance suite
(``docs/work/M04-20.md`` criterion 5, decision 6).

The seams sit between the backend and the transport (``smb_support.Wires``): a hook acts host-side
in the share directory at a chosen request, a rewrite changes a request's path as a server
traversing a junction would, and an ``after`` changes what a request returns. The redirect case
alters the decrypted CREATE response inside the library (``GuardedConnection._decrypt``), as a
server answering ``STATUS_STOPPED_ON_SYMLINK`` would. Every tree is synthetic.
"""

from __future__ import annotations

import dataclasses
import os
import struct
from collections.abc import Iterator
from typing import Any

import anyio
import pytest

from brain.connectors.files import backend as backend_seam
from brain.connectors.files import smb_paths, smb_wire
from brain.connectors.files.backend import (
    Entry,
    TooLarge,
    Vanished,
    open_backend,
)
from brain.connectors.files.errors import ItemUnavailable
from brain.core.connector_api import ItemDenied, ItemGone
from tests.connectors.files import smb_support, support
from tests.connectors.files.smb_support import Area, HostWriter, Wires

pytestmark = pytest.mark.anyio

CONTENT = b"synthetic containment content"
OTHER = b"LEAK-CANARY-SMB-SWAPPED"
STOPPED_ON_SYMLINK = 0x8000_002D
CREATE = 0x0005


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


def _open(area: Area, share_path: str | None = None) -> Any:
    return open_backend(smb_support.smb_source(area.stand, share_path or area.name))


async def _listing(area: Area, below: tuple[str, ...] = ()) -> dict[str, Entry]:
    async with _open(area) as backend:
        return {e.name: e for e in await backend.list_directory(below)}


def _no_canary(value: object, *canaries: bytes) -> None:
    text = repr(value)
    for canary in (support.OUTSIDE_CANARY, OTHER, *canaries):
        assert canary.decode() not in text


async def _refused(call: Any) -> None:
    with pytest.raises(Vanished) as raised:
        await call
    assert raised.value.args == ()
    assert raised.value.__cause__ is None


def _path_of(args: tuple[Any, ...]) -> str:
    return str(args[0])


# Symbolic links ------------------------------------------------------------------------------


async def test_no_symbolic_link_is_ever_followed(area: Area) -> None:
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    writer.file("inside", CONTENT)
    targets = {
        "out_file": f"../{area.outside_name}/{support.OUTSIDE_NAME}",
        "out_dir": f"../{area.outside_name}",
        "absolute": str(area.outside),
        "dangling": "missing",
        "loop": "loop",
        "in_file": "inside",
        "in_dir": "d",
    }
    for name, target in targets.items():
        writer.symlink(name, target)
    writer.symlink("d/mid", f"../../{area.outside_name}")
    inside_id = smb_support.inode(area.root / "inside")
    canary_id = smb_support.inode(area.outside / support.OUTSIDE_NAME)
    async with _open(area) as backend:
        listed = {e.name: e for e in await backend.list_directory(())}
        assert set(listed) <= {"d", "inside", *targets}
        assert all(listed[n].kind in ("symlink", "special") for n in targets if n in listed)
        for name in targets:
            for file_id in (inside_id, canary_id):
                await _refused(backend.read_file((name,), file_id, 1000))
                await _refused(backend.access((name,), file_id))
            await _refused(backend.list_directory((name,)))
            await _refused(backend.read_file((name, support.OUTSIDE_NAME), canary_id, 1000))
            with pytest.raises(Vanished):
                await backend.stat_path((name, "x"))
        await _refused(backend.read_file(("d", "mid", support.OUTSIDE_NAME), canary_id, 1000))
        await _refused(backend.list_directory(("d", "mid")))
        inner = await backend.list_directory(("d",))
    assert {e.name for e in inner} <= {"f", "mid"}
    _no_canary((listed, inner))


# Changes between the listing and the read ---------------------------------------------------


async def test_two_files_swapped_between_listing_and_read(area: Area) -> None:
    writer = HostWriter(area.root)
    writer.file("a", CONTENT)
    writer.file("b", OTHER)
    listed = await _listing(area)
    os.rename(area.root / "a", area.root / "t")
    os.rename(area.root / "b", area.root / "a")
    os.rename(area.root / "t", area.root / "b")
    async with _open(area) as backend:
        await _refused(backend.read_file(("a",), listed["a"].file_id, 1000))
        await _refused(backend.access(("a",), listed["a"].file_id))
        assert (await backend.read_file(("b",), listed["a"].file_id, 1000)).content == CONTENT


async def test_a_file_grown_during_the_read_is_too_large(area: Area, wires: Wires) -> None:
    HostWriter(area.root).file("f", CONTENT)
    file_id = (await _listing(area))["f"].file_id

    def grow(name: str, args: tuple[Any, ...]) -> None:
        if name == "read":
            with open(area.root / "f", "ab") as handle:
                handle.write(b"x" * 64)

    wires.hooks.append(grow)
    async with _open(area) as backend:
        with pytest.raises(TooLarge) as raised:
            await backend.read_file(("f",), file_id, len(CONTENT) + 8)
    assert raised.value.args == ()


async def test_a_file_rewritten_during_the_read_is_a_torn_read(area: Area, wires: Wires) -> None:
    HostWriter(area.root).file("f", CONTENT)
    os.utime(area.root / "f", ns=(10**18, 10**18))  # an old mtime: the rewrite below changes it
    file_id = (await _listing(area))["f"].file_id
    done: list[bool] = []

    def rewrite(name: str, args: tuple[Any, ...]) -> None:
        if name == "read" and not done:
            done.append(True)
            with open(area.root / "f", "r+b") as handle:
                handle.write(OTHER[: len(CONTENT)])

    wires.hooks.append(rewrite)
    async with _open(area) as backend:
        await _refused(backend.read_file(("f",), file_id, 1000))


async def test_a_directory_replaced_by_a_link_before_the_read(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = (await _listing(area, ("d",)))["f"].file_id
    swapped: list[bool] = []

    def swap(name: str, args: tuple[Any, ...]) -> None:
        if name == "read" and not swapped:
            swapped.append(True)
            os.rename(area.root / "d", area.root / "moved")
            os.symlink("moved", area.root / "d")

    wires.hooks.append(swap)
    async with _open(area) as backend:
        await _refused(backend.read_file(("d", "f"), file_id, 1000))


async def test_a_directory_moved_out_after_the_read(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = (await _listing(area, ("d",)))["f"].file_id
    reads: list[bool] = []

    def move(name: str, args: tuple[Any, ...]) -> None:
        if name == "read":
            reads.append(True)
        elif name == "close" and reads and not (area.outside / "d").exists():
            os.rename(area.root / "d", area.outside / "d")
            writer.directory("d")

    wires.hooks.append(move)
    async with _open(area) as backend:
        await _refused(backend.read_file(("d", "f"), file_id, 1000))


async def test_a_directory_replaced_around_the_file_after_the_read(
    area: Area, wires: Wires
) -> None:
    """Another directory takes the name and the same file is moved into it: the file's own checks
    pass, and only the ids of the directories on the path tell."""
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = (await _listing(area, ("d",)))["f"].file_id
    reads: list[bool] = []

    def replace(name: str, args: tuple[Any, ...]) -> None:
        if name == "read":
            reads.append(True)
        elif name == "close" and reads and not (area.outside / "d").exists():
            os.rename(area.root / "d", area.outside / "d")
            writer.directory("d")
            os.rename(area.outside / "d" / "f", area.root / "d" / "f")

    wires.hooks.append(replace)
    async with _open(area) as backend:
        await _refused(backend.read_file(("d", "f"), file_id, 1000))
    assert reads
    assert (area.outside / "d").exists()


async def test_every_open_asks_not_to_follow_a_reparse_point(area: Area, wires: Wires) -> None:
    """``FILE_OPEN_REPARSE_POINT`` (0x00200000) on every ``CREATE``. The stand-in follows nothing
    either way, so the flag is checked on the requests."""
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = (await _listing(area, ("d",)))["f"].file_id
    async with _open(area) as backend:
        await backend.read_file(("d", "f"), file_id, 1000)
        await backend.access(("d", "f"), file_id)
        await backend.root_access()
        await backend.stat_path(("d", "f"))
    options = [args[2] for name, args in wires.log() if name == "create"]
    assert options
    assert all(option & 0x0020_0000 for option in options)


async def test_a_directory_with_the_reparse_attribute_is_refused(area: Area, wires: Wires) -> None:
    """A server that opens a junction itself: the handle has the name asked for, and only the
    attributes (``FILE_ATTRIBUTE_REPARSE_POINT``, 0x400) show it."""
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = (await _listing(area, ("d",)))["f"].file_id

    def junction(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "create" and _path_of(args).endswith("\\d"):
            return dataclasses.replace(result, attributes=result.attributes | 0x400)
        return result

    wires.afters.append(junction)
    async with _open(area) as backend:
        await _refused(backend.list_directory(("d",)))
        await _refused(backend.read_file(("d", "f"), file_id, 1000))
        await _refused(backend.access(("d", "f"), file_id))
        await _refused(backend.stat_path(("d", "f")))


@pytest.mark.parametrize("limit", [1, len(CONTENT) - 1, len(CONTENT)])
async def test_no_more_than_one_byte_past_the_limit_is_asked_for(
    area: Area, wires: Wires, limit: int
) -> None:
    HostWriter(area.root).file("f", CONTENT[:limit])
    file_id = (await _listing(area))["f"].file_id
    async with _open(area) as backend:
        read = await backend.read_file(("f",), file_id, limit)
    assert read.content == CONTENT[:limit]
    ends = [args[1] + args[2] for name, args in wires.log() if name == "read"]
    assert max(ends) == limit + 1


async def test_a_directory_swapped_before_the_re_check_discards_the_page(
    area: Area, wires: Wires
) -> None:
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    writer.directory("e")
    writer.file("e/LEAK-CANARY-SMB-1", OTHER)
    ended: list[bool] = []

    def swap(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "query_directory" and result is None and not ended:
            ended.append(True)
            os.rename(area.root / "d", area.root / "old")
            os.rename(area.root / "e", area.root / "d")
        return result

    wires.afters.append(swap)
    async with _open(area) as backend:
        await _refused(backend.list_directory(("d",)))


# Junctions and handle names -----------------------------------------------------------------


def _redirect(area: Area, component: str, to: str, only: int | None = None) -> Any:
    """A server traversing a junction at ``component``: the CREATE reaches ``to`` instead
    (only for a CREATE asking ``only`` access, when given)."""
    wanted = f"{area.name}\\{component}"

    def rewrite(name: str, args: tuple[Any, ...]) -> tuple[Any, ...]:
        path = _path_of(args) if args else ""
        if name != "create" or (only is not None and args[1] != only):
            return args
        if path == wanted or path.startswith(wanted + "\\"):
            return (f"{area.name}\\{to}{path[len(wanted) :]}", *args[1:])
        return args

    return rewrite


async def test_an_intermediate_junction_is_refused(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.directory("j")
    writer.file("j/f", CONTENT)
    writer.directory("beyond")
    writer.file("beyond/f", OTHER)
    file_id = (await _listing(area, ("j",)))["f"].file_id
    beyond_id = smb_support.inode(area.root / "beyond" / "f")
    wires.rewrites.append(_redirect(area, "j", "beyond"))
    async with _open(area) as backend:
        await _refused(backend.list_directory(("j",)))
        for wanted in (file_id, beyond_id):
            await _refused(backend.read_file(("j", "f"), wanted, 1000))
            await _refused(backend.access(("j", "f"), wanted))
        await _refused(backend.stat_path(("j", "f")))


async def test_a_junction_only_for_the_listing_is_refused(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.directory("j")
    writer.file("j/f", CONTENT)
    writer.directory("beyond")
    writer.file("beyond/LEAK-CANARY-SMB-2", OTHER)
    wires.rewrites.append(_redirect(area, "j", "beyond", only=smb_paths.LIST))
    async with _open(area) as backend:
        await _refused(backend.list_directory(("j",)))


async def test_a_case_only_sibling_junction_is_refused(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.directory("sub")
    writer.file("sub/f", CONTENT)
    writer.directory("SUB")
    writer.file("SUB/LEAK-CANARY-SMB-3", OTHER)
    wires.rewrites.append(_redirect(area, "sub", "SUB"))
    async with _open(area) as backend:
        await _refused(backend.list_directory(("sub",)))


async def test_a_mixed_case_share_path_is_accepted(area: Area) -> None:
    HostWriter(area.root).file("f", CONTENT)
    async with _open(area, area.name.upper()) as backend:
        names = {e.name for e in await backend.list_directory(())}
    assert names == {"f"}


async def test_a_name_outside_the_root_prefix_is_refused(
    area: Area, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The share root reports a volume-relative name (``vol``); a handle reporting the requested
    path without that prefix is not under the root."""
    HostWriter(area.root).file("f", CONTENT)
    original = smb_paths.record_root

    def record_root(wire: smb_wire.Wire, share_path: tuple[str, ...]) -> smb_paths.Root:
        root = original(wire, share_path)
        assert root.name == ""
        return smb_paths.Root("vol", root.name_class, root.serial, root.share_path)

    monkeypatch.setattr(smb_paths, "record_root", record_root)
    async with _open(area) as backend:
        await _refused(backend.list_directory(()))
        await _refused(backend.stat_path(("f",)))


# The two opens of a file --------------------------------------------------------------------


def _swap_before(area: Area, access: int) -> Any:
    done: list[bool] = []

    def hook(name: str, args: tuple[Any, ...]) -> None:
        if name == "create" and args[1] == access and _path_of(args).endswith("\\f") and not done:
            done.append(True)
            os.rename(area.root / "g", area.root / "f")

    return hook


async def test_a_swap_between_the_two_file_opens_is_refused(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.file("f", CONTENT)
    writer.file("g", OTHER)
    (area.root / "g").chmod(0o644)  # readable by fewer subjects (host-side)
    file_id = (await _listing(area))["f"].file_id
    wires.hooks.append(_swap_before(area, smb_paths.READ))
    async with _open(area) as backend:
        await _refused(backend.read_file(("f",), file_id, 1000))
    assert wires.log()[-1][0] == "close"  # nothing was read from the swapped file
    assert not [entry for entry in wires.log() if entry[0] == "read"]


async def test_a_swap_before_an_access_open_is_refused(area: Area, wires: Wires) -> None:
    writer = HostWriter(area.root)
    writer.file("f", CONTENT)
    writer.file("g", OTHER)
    file_id = (await _listing(area))["f"].file_id
    wires.hooks.append(_swap_before(area, smb_paths.DESCRIBE))
    async with _open(area) as backend:
        await _refused(backend.access(("f",), file_id))


# No redirect by the library -----------------------------------------------------------------


def _symlink_error(target: str) -> bytes:
    """The body of an SMB2 ERROR response with one symbolic-link error context whose relative
    target is ``target`` (MS-SMB2 2.2.2.2.1), built with the library's own structures."""
    from smbprotocol.exceptions import (
        SMB2ErrorContextResponse,
        SMB2ErrorResponse,
        SMB2SymbolicLinkErrorResponse,
    )

    link = SMB2SymbolicLinkErrorResponse()
    link["unparsed_path_length"] = 0
    link["flags"] = 1  # SYMLINK_FLAG_RELATIVE
    link.set_name(target, target)
    context = SMB2ErrorContextResponse()
    context["error_context_data"] = link.pack()
    error = SMB2ErrorResponse()
    error["error_context_count"] = 1
    error["error_data"] = [context]
    return bytes(error.pack())


async def test_the_library_never_follows_a_symlink_redirect(
    area: Area, monkeypatch: pytest.MonkeyPatch, wires: Wires
) -> None:
    from brain.connectors.files import smb_transport

    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    writer.file("LEAK-CANARY-SMB-4", OTHER)
    file_id = (await _listing(area, ("d",)))["f"].file_id
    armed: list[str] = []  # "armed" once the file's CREATE is sent, "forged" once answered
    sent: list[int] = []
    original_decrypt = smb_transport.GuardedConnection._decrypt
    original_send = smb_transport.GuardedConnection.send
    original_compound = smb_transport.GuardedConnection.send_compound

    def send(self: Any, message: Any, *args: Any, **kwargs: Any) -> Any:
        sent.append(int(message.COMMAND))
        return original_send(self, message, *args, **kwargs)

    def send_compound(self: Any, messages: Any, *args: Any, **kwargs: Any) -> Any:
        sent.extend(int(message.COMMAND) for message in messages)  # how the library redirects
        return original_compound(self, messages, *args, **kwargs)

    def decrypt(self: Any, message: Any) -> bytes:
        plain: bytes = original_decrypt(self, message)
        command = struct.unpack_from("<H", plain, 12)[0]
        if armed == ["armed"] and command == CREATE:
            armed.append("forged")
            header = bytearray(plain[:64])
            struct.pack_into("<I", header, 8, STOPPED_ON_SYMLINK)
            return bytes(header) + _symlink_error("..\\LEAK-CANARY-SMB-4")
        return plain

    monkeypatch.setattr(smb_transport.GuardedConnection, "_decrypt", decrypt)
    monkeypatch.setattr(smb_transport.GuardedConnection, "send", send)
    monkeypatch.setattr(smb_transport.GuardedConnection, "send_compound", send_compound)

    def arm(name: str, args: tuple[Any, ...]) -> None:
        if name == "create" and _path_of(args).endswith("\\d\\f") and not armed:
            armed.append("armed")
            sent.clear()

    wires.hooks.append(arm)
    async with _open(area) as backend:
        with pytest.raises(Vanished) as raised:
            await backend.read_file(("d", "f"), file_id, 1000)
    _no_canary(raised.value)
    assert armed == ["armed", "forged"]
    assert sent.count(CREATE) == 1  # no second CREATE for the link's target


async def test_a_listing_of_dot_entries_without_end_is_too_large(
    area: Area, monkeypatch: pytest.MonkeyPatch, wires: Wires
) -> None:
    """A server that never ends the listing and only repeats ``.`` and ``..``."""
    monkeypatch.setattr(backend_seam, "MAX_DIRECTORY_ENTRIES", 20)
    pages: list[bytes] = []

    def repeat(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name != "query_directory":
            return result
        pages.append(result if not pages else pages[0])
        assert len(pages) < 100, "the listing went on"
        return pages[0]

    wires.afters.append(repeat)
    async with _open(area) as backend:
        with pytest.raises(TooLarge):
            await backend.list_directory(())
    assert len(pages) == 12  # two entries a page, over the limit of 20 and the two names


# Each check on its own ----------------------------------------------------------------------


@pytest.mark.parametrize("call", ["access", "stat_path"])
async def test_a_directory_swapped_after_the_file_was_opened(
    area: Area, wires: Wires, call: str
) -> None:
    """The file is read through one directory and the path then names another: the directories
    are checked again before the facts are returned."""
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = smb_support.inode(area.root / "d" / "f")
    opened: list[str] = []
    swapped: list[str] = []

    def swap(name: str, args: tuple[Any, ...]) -> None:
        if name != "create":
            return
        path = _path_of(args)
        if opened and opened[-1].endswith("\\d\\f") and path == "":  # the re-check begins
            os.rename(area.root / "d", area.root / "old")
            os.mkdir(area.root / "d")
            swapped.append(path)
        opened.append(path)

    wires.hooks.append(swap)
    async with _open(area) as backend:
        if call == "access":
            await _refused(backend.access(("d", "f"), file_id))
        else:
            await _refused(backend.stat_path(("d", "f")))
    assert len(swapped) == 1


@pytest.mark.parametrize("node", ["d", "d\\f"], ids=["directory", "file"])
@pytest.mark.parametrize("call", ["access", "stat_path", "read_file", "list_directory"])
async def test_a_handle_on_another_volume_is_refused(
    area: Area, wires: Wires, call: str, node: str
) -> None:
    """A server that reports the name asked for, but another volume (a mount point it follows)."""
    writer = HostWriter(area.root)
    writer.directory("d")
    writer.file("d/f", CONTENT)
    file_id = smb_support.inode(area.root / "d" / "f")
    handles: list[bytes] = []
    altered: list[bytes] = []

    def move(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "create" and _path_of(args).endswith(f"{area.name}\\{node}"):
            handles.append(result.file_id)
        if name == "query_info" and args[0] in handles and args[1] == smb_wire.INFO_FILESYSTEM:
            altered.append(result)
            return result[:8] + bytes([result[8] ^ 0x01]) + result[9:]
        return result

    wires.afters.append(move)
    async with _open(area) as backend:
        if call == "access":
            await _refused(backend.access(("d", "f"), file_id))
        elif call == "stat_path":
            await _refused(backend.stat_path(("d", "f")))
        elif call == "read_file":
            await _refused(backend.read_file(("d", "f"), file_id, 1000))
        elif node == "d":
            await _refused(backend.list_directory(("d",)))
        else:
            assert await backend.list_directory(("d",)) == ()  # the file alone is left out
    assert altered


# A FIFO swapped in for a listed file --------------------------------------------------------


async def test_a_fifo_swapped_in_for_a_listed_file_is_unavailable(area: Area) -> None:
    HostWriter(area.root).file("f", CONTENT)
    src = smb_support.smb_source(area.stand, area.name)
    found = await support.discover(src)
    (ref,) = [item.ref for item in found.items if str(item.ref.path) == "f"]
    os.unlink(area.root / "f")
    os.mkfifo(area.root / "f")
    with anyio.fail_after(5), pytest.raises((ItemUnavailable, ItemDenied, ItemGone)) as raised:
        await support.fetch(src, ref)
    _no_canary(raised.value)
