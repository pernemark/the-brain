"""The limit on the bytes of the descriptors one group holds (``docs/work/M04-28.md``): what is
held, the group done again without the cache, and the same result. The memory over a scripted
wire (``scripted_wire``), the rest against the stand-in. Synthetic trees only.
"""

from __future__ import annotations

import itertools
import tracemalloc
import uuid
from collections import Counter
from collections.abc import Iterator
from typing import Any

import pytest

from brain.connectors.files import groups as group_runs
from brain.connectors.files import smb_backend, smb_facts, smb_paths, smb_wire, walk_phase
from brain.connectors.files.smb_backend import SmbBackend
from brain.connectors.files.smb_paths import ATTRIBUTES, DESCRIBE
from brain.core.connector_api import Change, Checkpoint, Source
from tests.connectors.files import smb_support, smb_writer, support
from tests.connectors.files.group_seam import GROUP as IN_GROUP
from tests.connectors.files.group_seam import (
    Evidence,
    Groups,
    hold_change_time,
    kinds,
    to_sweep,
    without_cache,
)
from tests.connectors.files.scripted_wire import ScriptedWire
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area, principal
from tests.connectors.files.smb_support import Wires
from tests.connectors.files.test_smb_group_same import Found, Tree

pytestmark = pytest.mark.anyio
MIB = 1024 * 1024
FILES = ("d/a", "d/b", "d/c", "top")


class Held:
    """The descriptors that the facts of the latest group hold, and what each group held at its
    begin."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.made: list[smb_facts.Facts] = []
        self.at_begin: list[int] = []
        original = smb_facts.Facts.__init__

        def init(facts: smb_facts.Facts, paths: smb_paths.Paths) -> None:
            original(facts, paths)
            self.made.append(facts)
            self.at_begin.append(held_by(facts))

        monkeypatch.setattr(smb_facts.Facts, "__init__", init)


def held_by(facts: smb_facts.Facts) -> int:
    return sum(len(node.descriptor or b"") for node in facts._nodes.values())


# The memory (criterion 1) -------------------------------------------------------------------


async def test_what_250_deep_files_with_the_largest_descriptors_hold() -> None:
    """Each file has 63 directories of its own above it: 1 GiB of descriptors without a limit."""
    wire = ScriptedWire()
    paths = smb_paths.Paths(wire, smb_paths.record_root(wire, ()))
    backend = SmbBackend(wire, paths, 0)
    files = [(f"f{number}", *["d"] * 62, "x") for number in range(group_runs.SIZE)]
    tries: list[int] = []
    past_limit = 0

    def check() -> None:
        nonlocal past_limit
        if backend._facts is None:
            return
        read = wire.described * smb_wire.DESCRIPTOR_LIMIT
        over = read > 16 * MIB
        past_limit += over
        assert held_by(backend._facts) == (0 if over else read)

    async def attempt() -> int:
        tries.append(wire.opened)
        for path in files:
            found = await backend.access(path, wire.id_of("\\".join(path)))
            assert len(found.nodes) == 65
            check()
        tries.append(wire.opened)
        return len(tries)

    wire.before_open = check
    tracemalloc.start()
    try:
        assert await group_runs.run(backend, attempt) == 4  # the second try's result
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"\npeak of the group: {peak / MIB:.1f} MiB")
    assert past_limit > 1000
    assert tries[1] == tries[2]  # the confirmation asked the server for nothing
    assert peak < 24 * MIB  # the limit, one file's own chain and the bookkeeping


async def test_a_small_descriptor_after_the_drop_is_not_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also when it would fit beside what was held before."""
    monkeypatch.setattr(smb_facts, "MAX_HELD_BYTES", 100)
    wire = ScriptedWire()
    wire.sizes = {"": 60, "large": 41, "small": 1}
    facts = smb_facts.Facts(smb_paths.Paths(wire, smb_paths.record_root(wire, ())))
    held = []
    for below in ((), ("large",), ("small",), ("large",)):
        read = [len(node.descriptor or b"") for node in facts.nodes(below)]
        assert read == [60, *(wire.sizes[name] for name in below)]
        held.append(held_by(facts))
    assert held == [60, 0, 0, 0]
    assert facts.confirm() is False


# At the limit, past it, and the next group (criteria 2 and 5) -------------------------------


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"b-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.fixture
def small(area: NtArea) -> NtArea:
    area.directory("d")
    for name in FILES:
        area.file(name)
    support.settle()
    return area


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    return Groups(monkeypatch, wires)


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Held:
    return Held(monkeypatch)


def _sizes(area: NtArea, *directories: str) -> int:
    """The bytes of the descriptors of the share root, the area and ``directories``."""
    with smb_writer.writer(area.stand) as top:
        paths = ("", area.name, *(f"{area.name}/{name}" for name in directories))
        return sum(len(top.descriptor(path)) for path in paths)


def _limit(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    monkeypatch.setattr(smb_facts, "MAX_HELD_BYTES", limit)


def _opens(log: list[tuple[str, tuple[Any, ...]]], access: int) -> Counter[str]:
    found = [args for name, args in log if name == "create" and args[1] == access]
    return Counter(str(args[0]) for args in found)


@pytest.mark.parametrize("over", [0, 1])
async def test_a_group_at_the_limit_and_one_byte_over(
    small: NtArea, groups: Groups, held: Held, monkeypatch: pytest.MonkeyPatch, over: int
) -> None:
    exact = _sizes(small, "d")
    _limit(monkeypatch, exact - over)
    seen: list[int] = []
    ends: list[int] = []  # the requests made when the confirmation began and ended
    groups.before_confirm.append(lambda: seen.append(held_by(held.made[-1])))
    groups.before_confirm.append(lambda: ends.append(len(groups.wires.log())))
    groups.after_confirm.append(lambda: ends.append(len(groups.wires.log())))
    batch = await support.changes(small.source(), None, guard=False)
    assert kinds(batch.changes) == {small.external_id(name): "added" for name in FILES}
    assert groups.confirmed == [not over]
    assert seen == [0 if over else exact]
    log, inner = groups.wires.log(), f"{small.name}\\d"
    first, asked, second = log[: ends[0]], log[ends[0] : ends[1]], log[ends[1] :]
    files = [f"{small.name}\\{name}".replace("/", "\\") for name in FILES]
    described = [_opens(part, DESCRIBE) for part in (first, asked, second)]
    assert [described[0][name] for name in files] == [1] * len(FILES)
    assert [described[2][name] for name in files] == [over] * len(FILES)
    if over:  # each file reads ``d`` for itself
        assert asked == []
        assert (described[0][inner], described[2][inner]) == (3, 3)
        # in the second try: its re-check, and the check before and after the file is hashed
        assert _opens(second, ATTRIBUTES)[inner] == 3 * (1 + 2)
    else:
        assert [part[inner] for part in described] == [1, 1, 0]


async def test_the_next_group_starts_empty(
    area: NtArea, groups: Groups, held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``d`` and its file pass the limit; the second group holds as much as is left of it."""
    area.directory("d")
    for name in ("d/a", "y", "z"):
        area.file(name)
    support.settle()
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 2)  # d, d/a | y, z
    _limit(monkeypatch, _sizes(area))
    batch = await support.changes(area.source(), None, guard=False)
    assert len(batch.changes) == 3
    assert groups.confirmed == [False, True]
    assert held.at_begin[:2] == [0, 0]
    assert held_by(held.made[0]) == 0
    assert held_by(held.made[1]) == _sizes(area)
    # the first try and the second without the cache, then once and its confirmation
    assert _opens(groups.wires.log(), DESCRIBE)[area.name] == 2 + 2


# The same result (criterion 3) --------------------------------------------------------------


class Limits:
    """The limit of each group that reads descriptors, in turn, for the walks and the sweeps of a
    test apart: one that every such group passes, one that none passes, and one between. So each
    three groups in a row have both kinds, whatever files the order of the ids puts in a group."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, groups: Groups, held: Held, area: NtArea
    ) -> None:
        above = _sizes(area)  # what every file of the area has above it
        turns = (above - 1, smb_facts.MAX_HELD_BYTES, above + 200)
        self.walk, self.sweep = itertools.cycle(turns), itertools.cycle(turns)
        self.current = self.walk
        limited = 0

        def hook(name: str, args: tuple[Any, ...]) -> None:
            nonlocal limited
            if groups.phase != IN_GROUP or name != "create" or args[1] != DESCRIBE:
                return
            if limited != len(held.made):  # the group's first descriptor
                limited = len(held.made)
                _limit(monkeypatch, next(self.current))

        groups.wires.hooks.append(hook)


async def _pass(
    src: Source,
    checkpoint: Checkpoint | None,
    evidence: Evidence,
    groups: Groups,
    limits: Limits,
) -> tuple[Found, Checkpoint, list[list[bool]]]:
    """One pass, and what each group of its walk and of its sweep was told."""
    evidence.take()
    groups.confirmed.clear()
    limits.current = limits.walk
    walked, checkpoint = await to_sweep(src, checkpoint)
    told = [list(groups.confirmed)]
    groups.confirmed.clear()
    limits.current = limits.sweep
    swept, _, after = await support.full_pass(src, checkpoint, guard=False)
    return ([*walked, *swept], evidence.take()), after, [*told, list(groups.confirmed)]


@pytest.mark.parametrize(
    ("seed", "closed", "page_size"),
    [(1, False, 100), (2, True, 100), (3, False, 7), (8, True, 7), (6, False, 1)],
)
async def test_groups_past_the_limit_give_what_a_pass_without_the_cache_gives(
    area: NtArea,
    groups: Groups,
    held: Held,
    monkeypatch: pytest.MonkeyPatch,
    seed: int,
    closed: bool,
    page_size: int,
) -> None:
    """The trees of ``test_smb_group_same``, with limits that some groups pass. ``closed``: the
    pass is incomplete, so its sweep reads descriptors too."""
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 8)
    monkeypatch.setattr(group_runs, "SIZE", 5)
    evidence = Evidence(monkeypatch)
    tree = Tree(area, seed, closed)
    limits = Limits(monkeypatch, groups, held, area)
    cached, plain = (
        smb_support.smb_source(area.stand, area.name, page_size=page_size) for _ in range(2)
    )
    ends: list[Checkpoint | None] = [None, None]
    walks: list[bool] = []
    sweeps: list[bool] = []
    changes: list[Change] = []
    for step in range(3):
        if step == 2:
            tree.change()
        support.settle()
        with_limit, ends[0], (walk, sweep) = await _pass(cached, ends[0], evidence, groups, limits)
        with monkeypatch.context() as patch:
            without_cache(patch)
            without, ends[1], _ = await _pass(plain, ends[1], evidence, groups, limits)
        assert with_limit == without
        walks += walk
        sweeps += sweep
        changes += with_limit[0]
    assert set(walks) == {True, False}
    assert set(sweeps) == ({True, False} if closed else {True})
    assert {change.kind for change in changes} == {"added", "changed", "renamed", "deleted"}


# Narrowed during such a group (criterion 4) -------------------------------------------------


@pytest.mark.parametrize("still", [False, True], ids=["moving", "held"])
@pytest.mark.parametrize("directory", ["", "d"])
async def test_a_directory_narrowed_after_the_limit_was_passed(
    small: NtArea,
    groups: Groups,
    held: Held,
    monkeypatch: pytest.MonkeyPatch,
    directory: str,
    still: bool,
) -> None:
    """Narrowed once ``d`` passed the limit and only ``top`` is left to read. With the
    ``ChangeTime`` held still only the lost confirmation tells."""
    evidence = Evidence(monkeypatch)
    src = small.source()
    _, _, checkpoint = await support.full_pass(src, guard=False)
    support.settle()
    evidence.take()
    if still:
        hold_change_time(groups.wires)
    _limit(monkeypatch, _sizes(small))
    groups.confirmed.clear()
    seen: list[int] = []

    def narrow() -> None:
        seen.append(held_by(held.made[-1]))
        small.grant(directory, GROUP)

    groups.when("\\top", DESCRIBE, narrow)
    batch = await support.changes(src, checkpoint, guard=False)
    below = [name for name in FILES if name.startswith(directory)]
    assert seen == [0]
    assert groups.confirmed == [False]
    assert kinds(batch.changes) == {small.external_id(name): "changed" for name in below}
    narrowed = frozenset({principal(small.account), principal(GROUP)})
    read = evidence.take()
    assert {name: read[name] == narrowed for name in FILES} == {n: n in below for n in FILES}
    later, _, _ = await support.full_pass(src, batch.next_checkpoint, guard=False)
    assert later == []
