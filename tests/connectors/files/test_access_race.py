"""Another process's activity, or a real change, during the access read of a directory
(``docs/work/M04-23.md`` criteria 1 to 4 and 6; D5, D13).

A directory's ``ctime`` moves with every entry made or removed in it. A read during which only
that moved is repeated, and counts when it and the read before it both ended in such activity and
gave the same facts. So other processes change nothing in the result, while an access change alone
is never accepted, even when it is taken back within each read. Every race is forced between two
steps of one read (``access_race``). Synthetic trees only, every host under ``.test``.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_access
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    ItemAccess,
    NodeAccess,
    Vanished,
    open_backend,
)
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.local_read import PROC_FD
from brain.core.connector_api import ItemRef, PermissionUnknown, Source
from tests.connectors.files import support
from tests.connectors.files.access_race import (
    FIRST_GROUP,
    SECOND_GROUP,
    Race,
    alternating,
    alternating_and_stirred,
    closed_to_others,
    constant,
    give_acl,
    once,
    quiet,
    stir,
    swap,
)
from tests.connectors.files.acl_support import acl_supported, set_acl
from tests.connectors.files.backend_conformance import posix
from tests.connectors.files.recorder import FDINFO, OsRecorder
from tests.connectors.files.support import Clock, Passes, file_id, umask_zero, write
from tests.connectors.files.test_access_errors import CHANGES, FACTS, FaultyOs

pytestmark = pytest.mark.anyio
HOST = "share.test"
OTHER = f"fs:other/{HOST}"
MAX_READS = 8  # the bound the work file sets, not read from the code
# After the file's read each directory's list is read once more (``docs/work/M12-105.md`` decision
# 5), where the read that counted was a quiet one; where it was not, there is no such look.
LAST_LOOK = 1


def _gid(group: int) -> str:
    return f"fs:gid/{HOST}/{group}"


def _src(root: Path) -> Source:
    return support.source(root, principal_host=HOST)


def _tree(root: Path) -> ItemRef:
    """``d/f.txt``, which every user may read."""
    if not acl_supported(root):
        pytest.fail("the test filesystem stores no POSIX ACLs (the races need them)")
    with umask_zero():
        file = write(root, "d/f.txt")
        file.chmod(0o644)
        (root / "d").chmod(0o755)
    return ItemRef(file_id(file), "d/f.txt")


async def _access(src: Source, ref: ItemRef) -> ItemAccess:
    names = tuple(str(ref.path).split("/"))
    async with open_backend(src) as backend:
        return posix(await backend.access(names, int(ref.external_id[4:])))


async def _root_access(src: Source) -> ItemAccess:
    async with open_backend(src) as backend:
        return posix(await backend.root_access())


async def _directory(src: Source, ref: ItemRef) -> NodeAccess:
    """The facts of the file's directory."""
    return (await _access(src, ref)).nodes[-2]


async def _principals(src: Source, ref: ItemRef) -> frozenset[str]:
    return frozenset((await FileShareConnector().permissions(src, ref)).principal_strings())


# --- other processes (criteria 1, 2 and 4) ------------------------------------------------


@pytest.mark.parametrize("where", ["above the root", "the root"])
async def test_the_root_guard_ignores_other_entries(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    write(root, "a.txt")
    write(root, "d/b.txt")
    passes = Passes(_src(root), clock)
    assert len(await passes.run()) == 2
    write(root, "a.txt", b"synthetic, again")
    clock.value = support.settle() + support.MARGIN
    directory = root if where == "the root" else root.parent
    race = Race(monkeypatch, directory, quiet)

    async def report() -> tuple[object, object]:
        found = await support.discover(passes.src)
        return found, await support.changes(passes.src, passes.checkpoint, apply=False)

    expected = await report()
    race.restart(constant(directory))
    assert await report() == expected
    assert race.reads > 0
    batch: Any = expected[1]
    assert [(c.kind, c.path) for c in batch.changes] == [("changed", "a.txt")]


async def test_a_narrowed_file_is_reported_in_the_same_pass(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    ref = _tree(open_root)
    passes = Passes(_src(open_root), clock)
    await passes.run()
    assert OTHER in await _principals(passes.src, ref)
    (open_root / "d/f.txt").chmod(0o600)

    def sibling() -> None:
        write(open_root, "d/sibling.txt")
        stir(open_root / "d")

    race = Race(monkeypatch, open_root / "d", once(sibling))
    found = await passes.run(guard=False)
    assert [(c.kind, c.path) for c in found] == [("changed", "d/f.txt")]
    assert race.reads == 2 + LAST_LOOK
    race.restart(constant(open_root / "d"))
    now = await _principals(passes.src, ref)
    assert now == {f"fs:uid/{HOST}/{os.geteuid()}"}


@pytest.mark.parametrize("where", ["above the root", "below the root"])
async def test_constant_activity_costs_one_more_read(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    ref = _tree(root)
    directory = root / "d" if where == "below the root" else root.parent
    race = Race(monkeypatch, directory, quiet)

    async def proc_reads() -> tuple[ItemAccess, list[str]]:
        recorder.events.clear()
        found = await _access(_src(root), ref)
        return found, [path for kind, path, _ in recorder.events if kind == "proc"]

    still, expected = await proc_reads()
    assert race.reads == 1 + LAST_LOOK
    race.restart(constant(directory))
    found, reads = await proc_reads()
    assert race.reads == 2  # accepted at the second
    assert len([p for p in reads if p.startswith(FDINFO)]) == len(found.nodes)
    assert sorted(reads) == sorted(expected)
    assert len(set(reads)) == len(reads)

    def facts(access: ItemAccess) -> list[tuple[object, ...]]:
        return [(n.kind, n.uid, n.gid, n.mode, n.acl, n.mount_id) for n in access.nodes]

    assert facts(found) == facts(still)
    assert recorder.violations == []
    assert recorder.opened == set()


# --- real changes (criterion 3) -----------------------------------------------------------


async def test_an_acl_change_during_the_read_is_seen(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = _tree(open_root)
    directory = open_root / "d"
    set_acl(directory, closed_to_others(FIRST_GROUP))
    race = Race(monkeypatch, directory, once(lambda: give_acl(directory, SECOND_GROUP)))
    node = await _directory(_src(open_root), ref)
    assert node.acl == closed_to_others(SECOND_GROUP)
    assert race.reads == 2 + LAST_LOOK


async def test_an_acl_change_after_a_stirred_read_is_seen(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ACL set inside the second read, after its value was taken: that read is refused, though it
    gave the facts of the first, because its last change was no entry."""
    support.needs_known_evidence()
    ref = _tree(open_root)
    directory = open_root / "d"
    set_acl(directory, closed_to_others(FIRST_GROUP))
    passes = Passes(_src(open_root), clock)
    await passes.run()
    before = await _principals(passes.src, ref)
    assert _gid(FIRST_GROUP) in before
    assert OTHER not in before

    def step(n: int) -> None:
        if n == 1:
            stir(directory)
        if n == 2:
            give_acl(directory, SECOND_GROUP)

    race = Race(monkeypatch, directory, step)
    node = await _directory(passes.src, ref)
    assert node.acl == closed_to_others(SECOND_GROUP)
    assert race.reads == 3 + LAST_LOOK

    set_acl(directory, closed_to_others(FIRST_GROUP))
    race.restart()
    found = await passes.run(guard=False)  # the same race inside a pass
    assert race.reads == 3 + LAST_LOOK
    assert [(c.kind, c.path) for c in found] == [("changed", "d/f.txt")]
    race.restart(quiet)
    now = await _principals(passes.src, ref)
    assert now == before - {_gid(FIRST_GROUP)} | {_gid(SECOND_GROUP)}


async def test_a_refused_read_is_never_compared_with(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ACL is changed and changed back in the second read, after its value was taken. Neither
    that read nor the one before it stands for the third: the fourth is the first that counts."""
    ref = _tree(open_root)
    directory = open_root / "d"
    set_acl(directory, closed_to_others(FIRST_GROUP))

    def step(n: int) -> None:
        if n == 2:
            give_acl(directory, SECOND_GROUP)
            give_acl(directory, FIRST_GROUP)
        else:
            stir(directory)

    race = Race(monkeypatch, directory, step)
    assert (await _directory(_src(open_root), ref)).acl == closed_to_others(FIRST_GROUP)
    assert race.reads == 4


@pytest.mark.parametrize("kind", ["strip", "chown"])
@pytest.mark.parametrize("times", [1, 2, MAX_READS - 1, MAX_READS])
async def test_access_swapped_around_the_acl_value_is_never_accepted(
    open_root: Path, monkeypatch: pytest.MonkeyPatch, kind: str, times: int
) -> None:
    """The mode and owner of one state with the ACL of the other, the same in every read: a
    stripped ACL would grant the owning group what neither state grants it."""
    support.needs_known_evidence()
    if kind == "chown" and not support.is_root():
        pytest.skip("this process cannot give a directory another owner (needs root)")
    ref = _tree(open_root)
    directory = open_root / "d"
    set_acl(directory, closed_to_others(FIRST_GROUP))
    src = _src(open_root)
    own, principals = await _directory(src, ref), await _principals(src, ref)
    race = Race(monkeypatch, directory, quiet)
    swap(race, directory, kind, times)
    if times == MAX_READS:
        with pytest.raises(BackendFailure):
            await _access(src, ref)
        assert race.reads == MAX_READS
        race.restart()
        with pytest.raises(PermissionUnknown):
            await FileShareConnector().permissions(src, ref)
        assert race.reads == MAX_READS
        return
    found = await _directory(src, ref)
    assert replace(found, ctime_ns=own.ctime_ns) == own
    assert race.reads == times + 1 + LAST_LOOK  # the first undisturbed one
    race.restart()
    assert await _principals(src, ref) == principals


async def test_the_limit_swaps_followed_by_entries_in_two_reads(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stated limit (``docs/work/M04-23.md``, second amendment of 2026-12-24, item 4): two reads
    in a row that each end in entry activity after a swap give the mixture. One does not, and the
    next undisturbed read gives the true state."""
    ref = _tree(open_root)
    directory = open_root / "d"
    set_acl(directory, closed_to_others(FIRST_GROUP))
    src = _src(open_root)
    race = Race(monkeypatch, directory, quiet)
    swap(race, directory, "strip", 1, stirred=True)
    assert (await _directory(src, ref)).acl == closed_to_others(FIRST_GROUP)
    assert race.reads == 2 + LAST_LOOK
    swap(race, directory, "strip", 2, stirred=True)
    mixture = await _directory(src, ref)
    assert (mixture.mode, mixture.acl) == (0o750, None)
    assert race.reads == 2
    race.before = quiet
    race.restart(quiet)
    assert (await _directory(src, ref)).acl == closed_to_others(FIRST_GROUP)


async def test_a_mode_change_during_the_read_is_vanished(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = _tree(open_root)
    directory = open_root / "d"
    race = Race(monkeypatch, directory, once(lambda: directory.chmod(0o700)))
    with pytest.raises(Vanished):
        await _access(_src(open_root), ref)
    assert race.reads == 1


@pytest.mark.parametrize("name", CHANGES)
async def test_a_directory_fact_changed_between_the_two_fstats(
    open_root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Every fact but the ``ctime`` ends the read at once. A ``ctime`` that moves alone in every
    read, with no entry made, may be an access change each time: no read counts."""
    ref = _tree(open_root)
    faulty = FaultyOs(os.stat(open_root / "d").st_ino)
    monkeypatch.setattr(local_access, "os", faulty)
    faulty.change = CHANGES[name]
    if name == "ctime":
        with pytest.raises(BackendFailure):
            await _access(_src(open_root), ref)
        assert faulty.fstats == 2 * MAX_READS
        return
    with pytest.raises(Vanished):
        await _access(_src(open_root), ref)
    assert faulty.fstats == 2


class ScriptedOs(FaultyOs):
    """``fstat`` of the target gives its ``ctime`` and ``mtime`` one new value every time, as entry
    activity does, and from the third call on (the second read) another value of the fact in
    ``change``."""

    def fstat(self, fd: int) -> Any:
        status = os.fstat(fd)
        if status.st_ino != self.target or self.change is None:
            return status
        self.fstats += 1
        facts = {name: getattr(status, name) for name in FACTS}
        facts["st_ctime_ns"] += self.fstats
        facts["st_mtime_ns"] = facts["st_ctime_ns"]
        field, value = self.change
        if self.fstats > 2:
            facts[field] = value(facts[field])
        return SimpleNamespace(**facts)


@pytest.mark.parametrize("name", [name for name in CHANGES if name != "ctime"])
async def test_a_fact_changed_between_two_reads_needs_a_third(
    open_root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    ref = _tree(open_root)
    scripted = ScriptedOs(os.stat(open_root / "d").st_ino)
    monkeypatch.setattr(local_access, "os", scripted)
    scripted.change = CHANGES[name]
    await _access(_src(open_root), ref)
    assert scripted.fstats == 6


@pytest.mark.parametrize("changes", [alternating, alternating_and_stirred])
async def test_an_alternating_acl_gives_no_evidence(
    open_root: Path,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    changes: Callable[[Path], Callable[[int], None]],
) -> None:
    support.needs_known_evidence()
    ref = _tree(open_root)
    directory = open_root / "d"
    set_acl(directory, closed_to_others(FIRST_GROUP))
    passes = Passes(_src(open_root), clock)
    (first,) = await passes.run()
    assert _gid(FIRST_GROUP) in await _principals(passes.src, ref)

    race = Race(monkeypatch, directory, changes(directory))
    with pytest.raises(BackendFailure):
        await _access(passes.src, ref)
    assert race.reads == MAX_READS
    race.restart()
    with pytest.raises(PermissionUnknown) as raised:
        await FileShareConnector().permissions(passes.src, ref)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert race.reads == MAX_READS
    race.restart()
    # Reported with unknown evidence, not left out with the evidence it had.
    (change,) = await passes.run(guard=False)
    assert race.reads == MAX_READS
    assert (change.kind, change.path) == ("changed", "d/f.txt")
    assert change.change_key != first.change_key


async def test_another_mechanism_that_comes_and_goes_gives_no_evidence(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = _tree(open_root)
    directory = open_root / "d"
    race = Race(monkeypatch, directory, constant(directory))
    real, inode = local_access.list_attributes, os.stat(directory).st_ino

    def list_attributes(link: str) -> list[str]:
        extra = os.stat(link).st_ino == inode and race.reads % 2
        return [*real(link), "user.NTACL"] if extra else real(link)

    monkeypatch.setattr(local_access, "list_attributes", list_attributes)
    with pytest.raises(BackendFailure):
        await _access(_src(open_root), ref)
    assert race.reads == MAX_READS


@pytest.mark.parametrize("changes", [alternating, alternating_and_stirred])
async def test_an_alternating_acl_on_the_root_fails_the_listing(
    open_root: Path,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    changes: Callable[[Path], Callable[[int], None]],
) -> None:
    _tree(open_root)
    set_acl(open_root, closed_to_others(FIRST_GROUP))
    passes = Passes(_src(open_root), clock)
    await passes.run()
    race = Race(monkeypatch, open_root, changes(open_root))
    for call in (
        lambda: support.changes(passes.src, None, guard=False, apply=False),
        lambda: support.discover(passes.src, guard=False),
    ):
        race.restart()
        with pytest.raises(ListingFailed):
            await call()
        assert race.reads == MAX_READS


# --- containment of repeated reads (criterion 6) ------------------------------------------


@pytest.mark.parametrize("where", ["above the root", "the root", "below the root"])
@pytest.mark.parametrize(
    ("step", "error", "reads"),
    [
        (constant, None, 2),
        (alternating, BackendFailure, MAX_READS),
        (alternating_and_stirred, BackendFailure, MAX_READS),
        (lambda d: once(lambda: d.chmod(0o700)), Vanished, 1),
        (lambda d: lambda n: stir(d) if n == 1 else d.chmod(0o710), Vanished, 2),
    ],
    ids=["accepted", "run out", "run out, stirred", "changed", "changed in the second"],
)
async def test_repeated_reads_are_contained(
    root: Path,
    recorder: OsRecorder,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    step: Callable[[Path], Callable[[int], None]],
    error: type[BackendError] | None,
    reads: int,
) -> None:
    ref = _tree(root)
    directory = {"above the root": root.parent, "the root": root, "below the root": root / "d"}[
        where
    ]
    set_acl(directory, closed_to_others(FIRST_GROUP))
    calls: list[Callable[[], Awaitable[ItemAccess]]] = [lambda: _access(_src(root), ref)]
    if where != "below the root":
        calls.append(lambda: _root_access(_src(root)))
    race = Race(monkeypatch, directory, quiet)
    for call in calls:
        directory.chmod(0o750)
        set_acl(directory, closed_to_others(FIRST_GROUP))
        recorder.attributes.clear()
        race.restart(step(directory))
        if error is None:
            await call()
        else:
            with pytest.raises(BackendError) as raised:
                await call()
            assert type(raised.value) is error
        assert race.reads == reads
        (link,) = race.links  # every read through the node's one descriptor
        fd = int(link.removeprefix(PROC_FD))
        assert recorder.attributes.count(("listxattr", fd)) == reads
        assert recorder.attributes.count(("getxattr", fd)) == reads
        assert recorder.violations == []
        assert recorder.opened == set()
        assert recorder.duplicates == set()
        assert recorder.proc_fds == {}


def test_the_overflow_user_is_recognised() -> None:
    overflow = int(Path("/proc/sys/fs/overflowuid").read_text(encoding="ascii"))
    for ident in {overflow, 65534}:
        assert support.runs_as_overflow(ident, 12345)
        assert support.runs_as_overflow(12345, ident)
    assert not support.runs_as_overflow(12345, 12345)
    assert not support.runs_as_overflow(0, 0)


def test_the_race_changes_only_the_ctime(tmp_path: Path) -> None:
    """The seam itself: neither step touches a fact but the ``ctime`` (and the ACL value)."""
    set_acl(tmp_path, closed_to_others(FIRST_GROUP))
    before = os.stat(tmp_path)
    stir(tmp_path)
    middle = os.stat(tmp_path)
    give_acl(tmp_path, SECOND_GROUP)
    after = os.stat(tmp_path)
    assert before.st_ctime_ns < middle.st_ctime_ns < after.st_ctime_ns
    facts = [(s.st_mode, s.st_uid, s.st_gid, s.st_nlink) for s in (before, middle, after)]
    assert facts[0] == facts[1] == facts[2]
    assert os.getxattr(tmp_path, "system.posix_acl_access") == closed_to_others(SECOND_GROUP)
