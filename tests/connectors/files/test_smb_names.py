"""Names over SMB (``docs/work/M04-20.md`` criterion 5, ``docs/work/M04-6.md`` criterion 6).

Names are written host-side as bytes. The stand-in lists a name it cannot show over SMB (one with
``:`` or ``\\``, one that is not UTF-8, a device name such as ``CON``) under a mangled alias. The
handle then reports another name than the one asked for, so the file is ``special``: ``skipped``,
and never fetched.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

from brain.connectors.files import names_policy, smb_names_policy
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import Vanished, open_backend
from brain.core.connector_api import ConnectorError
from tests.connectors.files import smb_support, support
from tests.connectors.files.smb_support import Area, HostWriter
from tests.connectors.files.test_names import RULE_16

pytestmark = pytest.mark.anyio
OFFLINE = 0x1000
# Neither is valid UTF-8, so the stand-in may leave them out of its listing (Samba 4.19 lists the
# second under an alias, 4.24 lists neither); a listed surrogate is the seam test's case below.
NOT_UTF8 = (b"bad-\xff.txt", b"surrogate-\xed\xa0\x80")


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


async def test_rule_16_names_on_the_stand_in(area: Area) -> None:
    names = [*RULE_16, "\u0391", "%", "%u0041", "e\u0301"]
    contents = {name: f"synthetic {index}".encode() for index, name in enumerate(names)}
    for name, data in contents.items():
        HostWriter(area.root).file(name, data)
    src = smb_support.smb_source(area.stand, area.name)
    by_path = {i.ref.path: i for i in (await support.discover(src)).items}
    assert len(by_path) == len(names)
    for name, data in contents.items():
        item = by_path[names_policy.encode(name)]
        assert item.status == "available"
        assert (await support.fetch(src, item.ref)).content == data


@pytest.mark.parametrize(
    "raw",
    [b"b:ads", b"back\\slash", *NOT_UTF8, b"CON", b"NUL.txt"],
    ids=["colon", "backslash", "not utf-8", "surrogate", "device", "device with extension"],
)
async def test_a_name_smb_cannot_carry_is_skipped(area: Area, raw: bytes) -> None:
    with open(os.fsencode(area.root) + b"/" + raw, "wb") as handle:
        handle.write(b"synthetic odd")
    os.chmod(os.fsencode(area.root) + b"/" + raw, 0o666)
    HostWriter(area.root).file("plain", b"synthetic plain")
    src = smb_support.smb_source(area.stand, area.name)
    items = {i.ref.external_id: i for i in (await support.discover(src)).items}
    plain = items.pop(support.file_id(area.root / "plain"))
    assert (await support.fetch(src, plain.ref)).content == b"synthetic plain"
    assert len(items) == 1 or (raw in NOT_UTF8 and not items)
    for odd in items.values():
        assert odd.status == "skipped"
        with pytest.raises(ConnectorError):
            await support.fetch(src, odd.ref)
    assert [c.external_id for c in (await support.full_pass(src))[0]] == [plain.ref.external_id]


def _renamed(old: str, new: str) -> Any:
    """A seam over the listing: the entry ``old`` is listed as ``new`` (same length)."""
    before, after = (n.encode("utf-16-le", "surrogatepass") for n in (old, new))
    assert len(before) == len(after)

    def seam(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "query_directory" and result is not None:
            return result.replace(before, after)
        return result

    return seam


@pytest.mark.parametrize("name", ["odd:ads", "odd\\ads", "odd\ud800ads", "odd/ads"])
async def test_a_listed_name_that_is_not_one_component_is_special(
    area: Area, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A server that lists such a name (a seam): ``special``, and it is never opened."""
    HostWriter(area.root).file("odd-ads", b"synthetic")
    wires = smb_support.count_wires(monkeypatch)
    wires.afters.append(_renamed("odd-ads", name))
    async with open_backend(smb_support.smb_source(area.stand, area.name)) as backend:
        (entry,) = await backend.list_directory(())
        assert (entry.name, entry.kind) == (name, "special")
        before = wires.total()
        for call in (
            lambda: backend.read_file((name,), entry.file_id, 100),
            lambda: backend.access((name,), entry.file_id),
        ):
            with pytest.raises(Vanished):
                await call()
    sent = [args[0] for kind, args in wires.log() if kind == "create"]
    assert before > 0
    assert not any("odd" in path for path in sent)


async def test_an_offline_file_is_special(area: Area, monkeypatch: pytest.MonkeyPatch) -> None:
    """``FILE_ATTRIBUTE_OFFLINE`` in the listing (a seam): the file is not opened or read."""
    HostWriter(area.root).file("tape", b"synthetic")
    wires = smb_support.count_wires(monkeypatch)

    def offline(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name != "query_directory" or result is None:
            return result
        found, at = bytearray(result), 0
        while True:
            step = int.from_bytes(found[at : at + 4], "little")
            length = int.from_bytes(found[at + 60 : at + 64], "little")
            if found[at + 104 : at + 104 + length].decode("utf-16-le") == "tape":
                found[at + 56 : at + 60] = (OFFLINE | 0x20).to_bytes(4, "little")
            if not step:
                return bytes(found)
            at += step

    wires.afters.append(offline)
    src = smb_support.smb_source(area.stand, area.name)
    async with open_backend(src) as backend:
        (entry,) = await backend.list_directory(())
    assert entry.kind == "special"
    (item,) = (await support.discover(src)).items
    assert item.status == "skipped"
    opened = [args[1] for kind, args in wires.log() if kind == "create" and "tape" in args[0]]
    assert not any(access & w.FILE_READ_DATA for access in opened)


def test_a_component_with_a_separator_or_stream_is_refused() -> None:
    for name in ("a:b", "a\\b", "a/b", "a\x00b", ".", "..", "", "\ud800"):
        assert not smb_names_policy.component_ok(name)
    assert smb_names_policy.component_ok("a b.txt")
