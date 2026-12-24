"""NT evidence end to end on the stand-in (``docs/work/M04-20.md`` criterion 9) and the seam pins
of criterion 11 over SMB. Every descriptor is written over SMB by the test-side writer."""

from __future__ import annotations

import struct
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import (
    FileShareConnector,
    config_policy,
    evidence_calc,
    nt_calc,
    smb_backend,
)
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import (
    ItemAccess,
    NtItemAccess,
    TooLarge,
    Vanished,
    open_backend,
)
from brain.core.connector_api import ItemRef, PermissionUnknown, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.nt_encode import EVERYONE, allow, deny
from tests.connectors.files.smb_nt import (
    FILE_READ,
    FULL,
    GROUP,
    OTHER_GROUP,
    NtArea,
    nt_area,
    principal,
)
from tests.connectors.files.smb_support import Wires

pytestmark = pytest.mark.anyio


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"n-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


def _config(src: Source) -> config_policy.ShareConfig:
    return config_policy.parse(src.config)


async def _fresh(src: Source, path: str, external_id: str) -> frozenset[str] | None:
    """``nt_calc`` over an ``access`` of the test's own."""
    names = tuple(path.split("/"))
    async with open_backend(src) as backend:
        access = await backend.access(names, int(external_id.removeprefix("fid:")))
    assert type(access) is NtItemAccess
    nodes = [(node.kind, node.descriptor) for node in access.nodes]
    return nt_calc.evidence(nodes, smb_support.PRINCIPAL_HOST, [EVERYONE])


async def _permissions(src: Source, ref: ItemRef) -> frozenset[str] | None:
    before = datetime.now(UTC)
    try:
        found = await FileShareConnector().permissions(src, ref)
    except PermissionUnknown:
        return None
    assert before <= found.read_at <= datetime.now(UTC)
    return frozenset(found.principal_strings())


async def test_evidence_of_every_ref_equals_a_fresh_reading(area: NtArea) -> None:
    me = principal(area.account)
    area.file("group", GROUP)
    area.directory("closed", GROUP)
    area.file("closed/open", EVERYONE)
    area.file("denied")
    area.grant("denied", EVERYONE, more=[deny(GROUP, FILE_READ)])
    area.file("public")
    area.file("nobody")
    area.file("later", GROUP)
    src = area.source()
    # "closed/open" under a directory only GROUP and the account may traverse
    expected: dict[str, frozenset[str] | None] = {
        "group": frozenset({me, principal(GROUP)}),
        "closed/open": frozenset({me, principal(GROUP)}),
        "denied": None,
        "public": area.everyone,
        "nobody": area.everyone,
        "later": frozenset({me, principal(GROUP)}),
    }
    discovered = {str(i.ref.path): i.ref for i in (await support.discover(src)).items}
    batch = await support.changes(src, None)
    changed = {str(c.path): c.ref for c in batch.changes}
    assert set(discovered) == set(changed) == set(expected)
    area.grant("later", OTHER_GROUP)
    expected["later"] = frozenset({me, principal(OTHER_GROUP)})
    area.writer.set_dacl("nobody", [])
    expected["nobody"] = frozenset()  # an empty DACL: evidence, and nobody
    for path, wanted in expected.items():
        ext = area.external_id(path)
        refs = [discovered[path], changed[path], ItemRef(ext)]
        if path != "nobody":  # the platform's own account may not read it any more either
            refs.append((await support.fetch(src, discovered[path])).ref)
        assert await _fresh(src, path, ext) == wanted, path
        for ref in refs:
            assert await _permissions(src, ref) == wanted, path


async def test_the_share_declaration_narrows_the_evidence(area: NtArea) -> None:
    area.file("open", EVERYONE)
    ref = ItemRef(area.external_id("open"), "open")
    assert await _permissions(area.source([GROUP]), ref) == frozenset({principal(GROUP)})
    assert principal(EVERYONE) in (await _permissions(area.source([EVERYONE]), ref) or ())


async def test_a_descriptor_changed_between_the_two_readings_is_vanished(
    area: NtArea, wires: Wires
) -> None:
    """The basic information after the descriptor shows another change time (a seam: the stand-in
    answers a handle's facts as of its open). A file is read once; a directory is read again, and
    is vanished only when the time moves in every read (``docs/work/M12-43.md``)."""
    area.file("f", GROUP)
    src = area.source()
    async with open_backend(src) as backend:
        quiet = await backend.root_access()
    seen: dict[bytes, int] = {}
    every_read = False

    def later(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "query_info" and args[1:3] == (w.INFO_FILE, w.FILE_BASIC):
            seen[args[0]] = seen.get(args[0], 0) + 1
            if seen[args[0]] == 2 or (every_read and seen[args[0]] % 2 == 0):
                change = struct.unpack_from("<Q", result, 24)[0]
                return result[:24] + struct.pack("<Q", change + 10) + result[32:]
        return result

    wires.afters.append(later)
    ref = ItemRef(area.external_id("f"), "f")
    async with open_backend(src) as backend:
        with pytest.raises(Vanished):
            await backend.access(("f",), int(ref.external_id.removeprefix("fid:")))
        assert await backend.root_access() == quiet
        every_read = True
        with pytest.raises(Vanished):
            await backend.root_access()
    every_read = False
    assert await _permissions(src, ref) is None


async def test_an_oversized_descriptor_is_unknown(area: NtArea, wires: Wires) -> None:
    """The server's answer to a descriptor over ``DESCRIPTOR_LIMIT`` (65536): a seam."""
    area.file("f", GROUP)
    src = area.source()

    def oversized(name: str, args: tuple[Any, ...]) -> None:
        if name == "query_info" and args[1] == w.INFO_SECURITY:
            assert args[3] == w.DESCRIPTOR_LIMIT == 65536
            raise w.WireStatus(0xC000_0023)  # STATUS_BUFFER_TOO_SMALL

    wires.hooks.append(oversized)
    ref = ItemRef(area.external_id("f"), "f")
    async with open_backend(src) as backend:
        with pytest.raises(TooLarge):
            await backend.access(("f",), int(ref.external_id.removeprefix("fid:")))
    assert await _permissions(src, ref) is None


async def test_only_owner_group_and_dacl_are_asked_for(area: NtArea, wires: Wires) -> None:
    area.file("f", GROUP)
    assert await _permissions(area.source(), ItemRef(area.external_id("f"), "f")) is not None
    asked = [a[4] for n, a in wires.log() if n == "query_info" and a[1] == w.INFO_SECURITY]
    assert set(asked) == {w.OWNER_GROUP_DACL}
    assert w.OWNER_GROUP_DACL == 0x7


async def test_a_variant_never_reaches_the_other_calculation(
    area: NtArea, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area.file("f", EVERYONE)
    src = area.source()
    config = _config(src)
    async with open_backend(src) as backend:
        real = await backend.access(("f",), int(area.external_id("f").removeprefix("fid:")))
    assert type(real) is NtItemAccess
    assert evidence_calc.evidence(real, config, 1) is not None
    assert evidence_calc.evidence(real, config, 2) is None  # a node missing from the chain

    class Sub(NtItemAccess):
        pass

    assert evidence_calc.evidence(Sub(real.nodes), config, 1) is None
    assert not evidence_calc.root_trusted(Sub(real.nodes))
    host: dict[str, object] = {"principal_host": smb_support.PRINCIPAL_HOST}
    local_src = support.source_with(open_root, host)
    path = support.write(open_root, "f")
    async with open_backend(local_src) as backend:
        posix = await backend.access(("f",), path.stat().st_ino)
    assert type(posix) is ItemAccess
    assert evidence_calc.evidence(posix, _config(local_src), 1) is not None
    assert evidence_calc.evidence(real, _config(local_src), 1) is None
    assert evidence_calc.evidence(posix, config, 1) is None

    async def wrong(self: object, path: tuple[str, ...], file_id: int) -> ItemAccess:
        return posix

    monkeypatch.setattr(smb_backend.SmbBackend, "access", wrong)
    assert await _permissions(src, ItemRef(area.external_id("f"), "f")) is None


async def test_the_owner_alone_gets_nothing(area: NtArea) -> None:
    area.file("f", GROUP)
    area.writer.set_dacl("f", [allow(GROUP, FULL)])
    got = await _permissions(area.source(), ItemRef(area.external_id("f"), "f"))
    assert got == frozenset({principal(GROUP)})
