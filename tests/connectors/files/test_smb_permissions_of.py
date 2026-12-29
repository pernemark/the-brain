"""``permissions_of`` over SMB (``docs/work/M12-73.md`` criteria 2, 7 and 9): the same answers as
``permissions``, what one failure does to the others, and what is held. Against the stand-in, the
errors at the wire. Synthetic trees only.
"""

from __future__ import annotations

import asyncio
import os
import random
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import anyio
import pytest

from brain.connectors.files import FileShareConnector, smb_facts
from brain.connectors.files import smb_wire as w
from brain.connectors.files.errors import ListingFailed, RootUnavailable
from brain.connectors.files.smb_backend import SmbBackend
from brain.connectors.files.smb_paths import DESCRIBE
from brain.connectors.files.smb_status_policy import ACCESS_DENIED
from brain.core.connector_api import ConnectorError, ItemRef, KnownItem, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.evidence_support import Built, alone, together
from tests.connectors.files.group_seam import CONFIRM, GROUP, NONE, Groups, stir
from tests.connectors.files.smb_nt import nt_area
from tests.connectors.files.smb_relay import Relay
from tests.connectors.files.smb_support import Area, Connects, HostWriter, Wires
from tests.connectors.files.test_smb_group_same import Tree
from tests.connectors.files.test_smb_groups import IO_ERROR, _opens
from tests.connectors.files.test_smb_limits import HANG, _silent_from, _until

pytestmark = pytest.mark.anyio
FILES = ("a", "d/b", "d/c", "e/f", "e/g")


@pytest.fixture
def area() -> Iterator[Area]:
    for made in smb_support.area_fixture():
        writer = HostWriter(made.root)
        for directory in ("d", "e"):
            writer.directory(directory)
        for name in FILES:
            writer.file(name, b"synthetic")
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    support.settle()
    return Groups(monkeypatch, wires)


class Roots:
    """Counts ``root_access``; ``before`` runs before each."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked = 0
        self.before: Callable[[], object] | None = None
        original = SmbBackend.root_access

        async def root_access(backend: SmbBackend) -> Any:
            self.asked += 1
            if self.before is not None:
                self.before()
            return await original(backend)

        monkeypatch.setattr(SmbBackend, "root_access", root_access)


@pytest.fixture
def roots(monkeypatch: pytest.MonkeyPatch) -> Roots:
    return Roots(monkeypatch)


def _source(area: Area, **extra: object) -> Source:
    return smb_support.smb_source(area.stand, area.name, **extra)  # type: ignore[arg-type]


def _refs(area: Area, *names: str) -> tuple[ItemRef, ...]:
    return tuple(ItemRef(support.file_id(area.root / n), n) for n in names or FILES)


def _refuse(wires: Wires, end: str, status: int, when: Callable[[], bool] = lambda: True) -> None:
    """Every CREATE of a path that ends in ``end`` answers with ``status`` while ``when()``."""

    def hook(name: str, args: tuple[Any, ...]) -> None:
        if name == "create" and str(args[0]).endswith(end) and when():
            raise w.WireStatus(status)

    wires.hooks.append(hook)


# The same evidence (criterion 2) ------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 4])
async def test_a_share_gives_what_permissions_gives(seed: int) -> None:
    """Over a generated tree, with files that are gone, in another place, replaced, closed to the
    platform or below a directory that is, and refs without a path, in any order."""
    with nt_area(smb_support.stand_in(), f"q-{uuid.uuid4().hex[:12]}") as area:
        tree = Tree(area, seed, closed=True)
        src = area.source()
        names = [*tree.files, "closed/inside"]
        refs = [ItemRef(area.external_id(name), name) for name in names]
        for ref in refs[4:7]:
            support.view_of(src).put(
                KnownItem(ref.external_id, str(ref.path), False, "sha256:" + "0" * 64, None)
            )
        refs[4:7] = [ItemRef(ref.external_id) for ref in refs[4:7]]
        os.unlink(area.root / names[0])
        os.rename(area.root / names[1], area.root / "moved")
        os.rename(area.root / names[2], area.root / names[3])
        area.writer.set_dacl(names[7], [])
        refs += [ItemRef("fid:18446744073709551615", "never"), ItemRef("fid:12345678901234")]
        random.Random(seed).shuffle(refs)
        expected = await alone(src, refs)
        assert "unknown" in expected.values()
        assert len(set(expected.values())) > 2
        half = len(refs) // 2
        for order in (refs, refs[::-1], refs[half:] + refs[:half]):
            assert await together(src, order) == expected


async def test_a_directory_that_fails_once(area: Area, groups: Groups, roots: Roots) -> None:
    """Its first file is unknown, and the next one asks for the directory again."""
    failed: list[bool] = []

    def once() -> bool:
        failed.append(True)
        return len(failed) == 1

    _refuse(groups.wires, "\\d", IO_ERROR, once)
    refs = _refs(area)
    found = await together(_source(area), refs)
    assert [found[ref.external_id] == "unknown" for ref in refs] == [False, True] + [False] * 3
    assert (groups.confirmed, roots.asked) == ([True], 1)


# Failures (criterion 7) ---------------------------------------------------------------------


async def test_one_file_of_250_with_a_status_nobody_knows(
    area: Area, groups: Groups, roots: Roots
) -> None:
    writer = HostWriter(area.root)
    names = [f"{directory}/n{number}" for directory in ("d", "e") for number in range(125)]
    for name in names:
        writer.file(name, b"synthetic")
    refs = _refs(area, *names)
    _refuse(groups.wires, "\\d\\n77", IO_ERROR)
    found = await together(_source(area), refs)
    odd = support.file_id(area.root / "d" / "n77")
    assert [ext for ext, value in found.items() if value == "unknown"] == [odd]
    assert (len(found), groups.confirmed, roots.asked) == (250, [True], 1)


@pytest.mark.parametrize(
    "place", ["first directory", "middle", "last file", "confirmation", "second try", "root"]
)
async def test_a_lost_connection_answers_for_nobody(
    area: Area, groups: Groups, roots: Roots, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """The socket is ended at that place; no file is unknown because of it."""
    recorder = Connects(monkeypatch)

    def lost() -> None:
        groups.wires.opened[-1].inner.abort()

    if place == "first directory":
        groups.when("", DESCRIBE, lost)
    elif place == "middle":
        groups.when("\\d\\c", DESCRIBE, lost)
    elif place == "last file":
        groups.before_confirm.append(lost)
    elif place == "confirmation":
        groups.when("\\d", DESCRIBE, lost, phase=CONFIRM)
    elif place == "second try":
        groups.before_confirm.append(lambda: stir(area.root))
        groups.when("\\d\\c", DESCRIBE, lost, phase=NONE)
    else:
        _refuse(groups.wires, "\\a", IO_ERROR)
        roots.before = lost
    with pytest.raises(ConnectorError) as raised:
        await together(_source(area), _refs(area))
    at_confirmation = place in ("last file", "confirmation")
    assert type(raised.value) is (ListingFailed if at_confirmation else RootUnavailable)
    assert raised.value.__context__ is None
    assert recorder.held() == []


@pytest.mark.parametrize("second", [False, True], ids=["first try", "second try"])
@pytest.mark.parametrize("root", ["gone", "closed"])
async def test_one_file_fails_and_then_the_root(
    area: Area, groups: Groups, roots: Roots, root: str, second: bool
) -> None:
    """Whatever the share root answers but itself ends the call."""
    if second:
        groups.before_confirm.append(lambda: stir(area.root))
    phase = NONE if second else GROUP
    _refuse(groups.wires, "\\e\\g", IO_ERROR, lambda: groups.phase == phase)
    if root == "gone":
        roots.before = lambda: os.rename(area.root, area.outside / "aside")
    else:
        _refuse(groups.wires, area.name, ACCESS_DENIED, lambda: roots.asked > 0)
    with pytest.raises(RootUnavailable):
        await together(_source(area), _refs(area))
    assert (roots.asked, groups.confirmed) == (1, [False] if second else [])


async def test_a_root_renamed_away_before_the_first_file(
    area: Area, groups: Groups, roots: Roots
) -> None:
    """Every file is gone, and the group holds no directory of the source that could tell."""
    refs = _refs(area)
    groups.when("", DESCRIBE, lambda: os.rename(area.root, area.outside / "aside"))
    with pytest.raises(RootUnavailable):
        await together(_source(area), refs)
    assert roots.asked == 1


@pytest.mark.parametrize("native", [True, False], ids=["task", "scope"])
@pytest.mark.parametrize("place", ["group", "root", "confirmation", "second try"])
async def test_a_cancelled_call_is_over_when_it_returns(
    area: Area, monkeypatch: pytest.MonkeyPatch, wires: Wires, native: bool, place: str
) -> None:
    with Relay(area.stand.host, area.stand.port) as relay:
        recorder = Connects(monkeypatch)
        relay.connect = recorder.original
        groups = Groups(monkeypatch, wires)
        silent: list[int] = []

        def stop() -> None:
            _silent_from(relay, 0)
            silent.append(len(relay.client))

        if place == "group":
            groups.when("\\d\\b", DESCRIBE, stop)
        elif place == "root":
            _refuse(wires, "\\a", IO_ERROR)
            groups.when(area.name, DESCRIBE, stop, nth=2)
        elif place == "confirmation":
            groups.when("\\d", DESCRIBE, stop, phase=CONFIRM)
        else:
            groups.before_confirm.append(lambda: stir(area.root))
            groups.when("\\d\\b", DESCRIBE, stop, phase=NONE)
        src, refs = _source(area, port=relay.port), _refs(area)

        async def call() -> None:
            await FileShareConnector().permissions_of(src, refs)

        def waiting() -> bool:
            return bool(silent) and len(relay.client) > silent[0]

        with anyio.fail_after(HANG):
            if native:
                task = asyncio.create_task(call())
                await _until(waiting)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                async with anyio.create_task_group() as running:
                    running.start_soon(call)
                    await _until(waiting)
                    running.cancel_scope.cancel()
        assert recorder.held() == []


# Bounds (criterion 9) -----------------------------------------------------------------------


async def test_descriptors_over_the_limit_are_not_held(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Then the group is done twice, as in ``changes`` (``docs/work/M04-28.md``)."""
    refs = _refs(area)
    expected = await alone(_source(area), refs)
    groups.confirmed.clear()  # each read by itself is a group of one (``docs/work/M12-105.md``)
    monkeypatch.setattr(smb_facts, "MAX_HELD_BYTES", 300)
    assert await together(_source(area), refs) == expected
    assert groups.confirmed == [False]
    assert "unknown" not in expected.values()


async def test_nothing_is_kept_for_the_next_call(area: Area, groups: Groups) -> None:
    """Also on one connector: a connection of its own, and each directory read and confirmed."""
    connector, src, refs = FileShareConnector(), _source(area), _refs(area)
    for call in (1, 2):
        before = len(groups.wires.log())
        await connector.permissions_of(src, refs)
        assert len(groups.wires.opened) == call
        opened = _opens(groups.wires, DESCRIBE, before)
        assert [opened[name] for name in ("", area.name, f"{area.name}\\d")] == [2, 2, 2]
        assert opened[f"{area.name}\\d\\b"] == 1


@pytest.mark.parametrize("confirmed", [True, False])
async def test_the_loop_gets_its_turns(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch, confirmed: bool
) -> None:
    """At most two files are built between two turns, and nothing of the first try is held during
    the second."""
    writer = HostWriter(area.root)
    names = [f"d/n{number}" for number in range(30)]
    for name in names:
        writer.file(name, b"synthetic")
    if not confirmed:
        groups.before_confirm.append(lambda: stir(area.root))
    built = Built(monkeypatch)
    found = await built.watched(_source(area), _refs(area, *names))
    assert "unknown" not in found.values()
    assert groups.confirmed == [confirmed]
    assert len(built.at) == (len(names) if confirmed else 2 * len(names))
    assert built.most_in_a_turn() <= 2
    if not confirmed:
        assert built.alive_before[len(names)] == 0
