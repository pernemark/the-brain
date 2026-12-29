"""What a group is: done twice on a busy share and counted once, its errors, and how far its cached
facts reach (``docs/work/M04-25.md`` criteria 7 to 9). Races and errors at the wire
(``group_seam``), against the stand-in. Synthetic trees only.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterator
from typing import Any

import anyio
import pytest

from brain.connectors.files import (
    FileShareConnector,
    key_calc,
    passes,
    smb_backend,
    walk_phase,
)
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import BackendFailure, NtItemAccess, Vanished, open_backend
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.smb_paths import ATTRIBUTES, DESCRIBE, LIST
from brain.connectors.files.smb_status_policy import ACCESS_DENIED, OBJECT_NAME_NOT_FOUND
from brain.core.connector_api import Change, Checkpoint, ItemRef, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.group_seam import CONFIRM, GROUP, Evidence, Groups, stir, to_sweep
from tests.connectors.files.smb_relay import Relay
from tests.connectors.files.smb_support import Area, Connects, HostWriter, Wires
from tests.connectors.files.test_smb_limits import HANG, _silent_from, _until

pytestmark = pytest.mark.anyio
FILES = ("d/a", "d/b", "d/c", "d/e", "top")
CONTENT = b"synthetic"
IO_ERROR = 0xC000_009C


@pytest.fixture
def area() -> Iterator[Area]:
    for made in smb_support.area_fixture():
        HostWriter(made.root).directory("d")
        for name in FILES:
            HostWriter(made.root).file(name, CONTENT)
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)
    support.settle()
    return Groups(monkeypatch, wires)


def _source(area: Area, **extra: object) -> Source:
    return smb_support.smb_source(area.stand, area.name, **extra)  # type: ignore[arg-type]


def _opens(wires: Wires, access: int, since: int = 0) -> Counter[str]:
    """The CREATEs asking for ``access`` after the first ``since`` requests, by path."""
    found = [args for name, args in wires.log()[since:] if name == "create"]
    return Counter(str(args[0]) for args in found if args[1] == access)


# A busy share (criterion 7) -----------------------------------------------------------------


def _busy(area: Area, groups: Groups) -> None:
    """An entry is made and removed in ``d`` and in the root in every group, once the group holds
    them."""

    def hook(name: str, args: tuple[Any, ...]) -> None:
        if groups.phase == GROUP and name == "create" and args[1] in (DESCRIBE, LIST):
            stir(area.root / "d")
            stir(area.root)

    groups.wires.hooks.append(hook)


async def _pages(src: Source) -> list[list[Change]]:
    pages: list[list[Change]] = []
    checkpoint = None
    while True:
        batch = await support.changes(src, checkpoint, guard=False)
        pages.append(list(batch.changes))
        checkpoint = batch.next_checkpoint
        if batch.complete:
            return pages


@pytest.mark.parametrize("limit", ["none", "page_size", "visits", "hashed"])
async def test_a_busy_share_gives_the_same_pages(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Every group is done exactly twice, and nothing is reported or counted twice."""
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 4)
    if limit == "visits":
        monkeypatch.setattr(passes, "VISIT_BUDGET", 3)
    if limit == "hashed":
        monkeypatch.setattr(passes, "HASH_BUDGET", 2 * len(CONTENT))
    extra: dict[str, object] = {"page_size": 2} if limit == "page_size" else {}
    quiet = await _pages(_source(area, **extra))
    assert set(groups.confirmed) == {True}
    assert sorted(str(c.path) for page in quiet for c in page) == sorted(FILES)
    groups.confirmed.clear()
    before = len(groups.wires.log())
    support.settle()
    _busy(area, groups)
    assert await _pages(_source(area, **extra)) == quiet
    assert set(groups.confirmed) == {False}
    described = _opens(groups.wires, DESCRIBE, before)
    assert [described[f"{area.name}\\{name}".replace("/", "\\")] for name in FILES] == [2] * 5


async def test_a_busy_sweep_looks_each_file_up_twice(area: Area, groups: Groups) -> None:
    src = _source(area)
    _, checkpoint = await to_sweep(src, None)
    groups.confirmed.clear()
    before = len(groups.wires.log())
    _busy(area, groups)
    batch = await support.changes(src, checkpoint, guard=False)
    assert (batch.changes, batch.complete) == ((), True)
    assert groups.confirmed == [False]
    listed = _opens(groups.wires, LIST, before)
    assert listed[f"{area.name}\\d"] == 2 * 4


async def test_a_file_met_at_two_paths_of_one_page(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second report is chained to the first one of the page, not to the one of the try that
    was dropped."""
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 1)
    writer = HostWriter(area.root)
    writer.directory("x")
    ext = support.file_id(area.root / "d" / "e")
    groups.when("\\x", LIST, lambda: writer.rename("d/e", "x/later"), phase="none")
    _busy(area, groups)
    batch = await support.changes(_source(area), None, guard=False)
    assert set(groups.confirmed) == {False}
    first, second = [c for c in batch.changes if c.external_id == ext]
    assert (first.kind, first.path) == ("added", "d/e")
    assert (second.kind, second.path) == ("renamed", "x/later")
    state = key_calc.state_of(second.change_key)
    assert state is not None
    assert second.change_key == key_calc.change_key(state, first.change_key)
    assert len(batch.changes) == len(FILES) + 1


# Errors (criterion 8) -----------------------------------------------------------------------


def _fail(groups: Groups, phase: str, end: str, error: Exception, access: int = 0) -> None:
    """The first CREATE in ``phase`` of a path that ends in ``end`` (asking for ``access``, when
    given) fails."""
    failed: list[bool] = []

    def hook(name: str, args: tuple[Any, ...]) -> None:
        if groups.phase != phase or name != "create" or failed:
            return
        if str(args[0]).endswith(end) and access in (0, args[1]):
            failed.append(True)
            raise error

    groups.wires.hooks.append(hook)


@pytest.mark.parametrize("status", [OBJECT_NAME_NOT_FOUND, ACCESS_DENIED])
@pytest.mark.parametrize("sweeps", [False, True], ids=["walk", "sweep"])
async def test_a_directory_gone_or_closed_at_the_confirmation(
    area: Area, groups: Groups, status: int, sweeps: bool
) -> None:
    src = _source(area)
    checkpoint: Checkpoint | None = None
    if sweeps:
        _, checkpoint = await to_sweep(src, None)
    groups.confirmed.clear()
    _fail(groups, CONFIRM, "\\d", w.WireStatus(status))
    batch = await support.changes(src, checkpoint, guard=False)
    assert groups.confirmed == [False]
    assert len(batch.changes) == (0 if sweeps else len(FILES))


@pytest.mark.parametrize("error", [w.WireStatus(IO_ERROR), w.WireFailure()], ids=["status", "wire"])
@pytest.mark.parametrize("sweeps", [False, True], ids=["walk", "sweep"])
async def test_a_failure_at_the_confirmation_fails_the_call(
    area: Area, groups: Groups, error: Exception, sweeps: bool
) -> None:
    src = _source(area)
    checkpoint: Checkpoint | None = None
    if sweeps:
        _, checkpoint = await to_sweep(src, None)
        (area.root / "d" / "a").unlink()
    _fail(groups, CONFIRM, "\\d", error)
    with pytest.raises(ListingFailed) as raised:
        await support.changes(src, checkpoint, guard=False)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize("status", [IO_ERROR, ACCESS_DENIED])
async def test_a_directory_that_fails_once(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """It fails that file as it does without the cache, and the next one reads it again."""
    evidence = Evidence(monkeypatch)
    _fail(groups, GROUP, "\\d", w.WireStatus(status), DESCRIBE)
    batch = await support.changes(_source(area), None, guard=False)
    assert groups.confirmed == [True]
    assert len(batch.changes) == len(FILES)
    assert [evidence.reads[name].failed for name in FILES] == [True, False, False, False, False]
    assert evidence.reads["d/b"].principals


@pytest.mark.parametrize("phase", [GROUP, CONFIRM])
@pytest.mark.parametrize("native", [True, False], ids=["task", "scope"])
@pytest.mark.parametrize("access", [DESCRIBE, ATTRIBUTES], ids=["changes", "discover"])
async def test_a_cancelled_group_is_over_when_it_returns(
    area: Area,
    monkeypatch: pytest.MonkeyPatch,
    wires: Wires,
    phase: str,
    native: bool,
    access: int,
) -> None:
    """While ``d`` is read for its descriptor in ``changes``, or for its id in ``discover``."""
    with Relay(area.stand.host, area.stand.port) as relay:
        recorder = Connects(monkeypatch)
        relay.connect = recorder.original
        groups = Groups(monkeypatch, wires)
        silent: list[int] = []

        def stop() -> None:
            _silent_from(relay, 0)
            silent.append(len(relay.client))

        groups.when("\\d", access, stop, phase=phase)
        src = smb_support.smb_source(area.stand, area.name, port=relay.port)

        async def call() -> None:
            if access == ATTRIBUTES:
                await FileShareConnector().discover(src)
            else:
                await FileShareConnector().changes(src, None)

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
        assert groups.confirmed == []


# Not further than a group (criterion 9) -----------------------------------------------------


async def test_each_group_reads_its_directories_again(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twice a group (the first read and the confirmation), for each group, call and instance."""
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 4)  # d, d/a, d/b, d/c | d/e, top
    root, inner = area.name, f"{area.name}\\d"
    support.settle()
    for _ in range(2):
        before = len(groups.wires.log())
        await support.changes(_source(area), None, guard=False)
        opened = _opens(groups.wires, DESCRIBE, before)
        assert (opened[root], opened[inner], opened[""]) == (4, 4, 4)
    assert groups.confirmed == [True] * 4


async def test_facts_do_not_outlive_their_group(area: Area, groups: Groups) -> None:
    number = smb_support.inode(area.root / "d" / "a")
    inner = f"{area.name}\\d"
    async with open_backend(_source(area)) as backend:
        for confirm in (True, False):
            await backend.begin_group()
            await backend.access(("d", "a"), number)
            assert await backend.end_group(confirm) is confirm
            before = len(groups.wires.log())
            await backend.access(("d", "a"), number)
            assert _opens(groups.wires, DESCRIBE, before)[inner] == 1
            assert _opens(groups.wires, ATTRIBUTES, before)[inner] == 1  # the re-check
        assert await backend.end_group() is False  # none was begun
        await backend.begin_group()
        await backend.access(("d", "a"), number)
        _fail(groups, CONFIRM, "\\d", w.WireFailure())
        with pytest.raises(BackendFailure):
            await backend.end_group()
        before = len(groups.wires.log())
        await backend.access(("d", "a"), number)
        assert _opens(groups.wires, DESCRIBE, before)[inner] == 1


async def test_permissions_and_fetch_between_two_pages(area: Area, groups: Groups) -> None:
    src = _source(area, page_size=1)
    ref = ItemRef(support.file_id(area.root / "d" / "a"), "d/a")
    connector = FileShareConnector()

    async def cost() -> list[int]:
        found = []
        for method in (connector.permissions, connector.fetch):
            before = groups.wires.total()
            await method(src, ref)
            found.append(groups.wires.total() - before)
        return found

    alone = await cost()
    assert alone[0] == 16 * 3 + 9  # a confirmed group of one
    batch = await support.changes(src, None, guard=False)
    assert await cost() == alone
    await support.changes(src, batch.next_checkpoint, guard=False)
    assert await cost() == alone


async def test_listings_in_a_group_check_their_whole_chain(area: Area, groups: Groups) -> None:
    """A read leaves the directories above the file to the group (``docs/work/M12-71.md``)."""
    number = smb_support.inode(area.root / "d" / "a")
    async with open_backend(_source(area)) as backend:

        async def cost() -> list[int]:
            found = []
            for call in (
                lambda: backend.read_file(("d", "a"), number, 1000),
                lambda: backend.list_directory(("d",)),
                backend.root_access,
            ):
                before = groups.wires.total()
                await call()
                found.append(groups.wires.total() - before)
            return found

        alone = await cost()
        await backend.begin_group()
        await backend.access(("d", "a"), number)
        assert await cost() == [alone[0] - 10 * 3, *alone[1:]]


async def test_the_file_itself_is_read_every_time(area: Area, groups: Groups) -> None:
    """Never from the cache, also in the group in which it was read before."""
    writer = HostWriter(area.root)
    number = smb_support.inode(area.root / "d" / "a")
    async with open_backend(_source(area)) as backend:
        await backend.begin_group()
        before = await backend.access(("d", "a"), number)
        assert (await backend.stat_path(("d", "a"))).file_id == number
        support.settle()
        (area.root / "d" / "a").chmod(0o644)
        after = await backend.access(("d", "a"), number)
        assert type(before) is type(after) is NtItemAccess
        assert before.nodes[:-1] == after.nodes[:-1]
        assert before.nodes[-1].ctime_ns < after.nodes[-1].ctime_ns
        writer.rename("d/b", "d/a")
        assert (await backend.stat_path(("d", "a"))).file_id != number
        with pytest.raises(Vanished):
            await backend.access(("d", "a"), number)
        assert await backend.end_group() is False
