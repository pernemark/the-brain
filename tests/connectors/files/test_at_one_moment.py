"""Where the file share says ``at_one_moment`` (``docs/work/M12-105.md`` criterion 5): for every
file of a quiet share; not where the last look at a local directory differs, or after a read that
was not quiet; over SMB not for a second try. And what a reconcile does with the scene of M12-104
in a group and in a second try. A lost call is put right by the next run (criterion 6). Synthetic
trees only."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_access, smb_facts, still
from brain.connectors.files.backend import BackendFailure
from brain.core.connector_api import ItemRef, PermissionEvidence, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.group_seam import Groups, stir
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area
from tests.connectors.files.support import umask_zero, write
from tests.connectors.files.test_access_race_engine import engine_url
from tests.connectors.files.test_smb_group_engine import _sees, _smb_rig

__all__ = ["engine_url"]

pytestmark = pytest.mark.anyio
HOST = "moment.test"
NAMES = ("a/b/f", "a/b/g")


async def _said(src: Source, refs: tuple[ItemRef, ...]) -> list[bool]:
    """``at_one_moment`` of one call for them all, in the order of ``refs``."""
    batch = await FileShareConnector().permissions_of(src, refs)
    found = {a.external_id: a.evidence for a in batch.answers}
    words: list[bool] = []
    for ref in refs:
        evidence = found[ref.external_id]
        assert evidence is not None
        words.append(evidence.at_one_moment)
    return words


async def _alone(src: Source, ref: ItemRef) -> PermissionEvidence:
    return await FileShareConnector().permissions(src, ref)


# A local share ------------------------------------------------------------------------------


class Local:
    def __init__(self, root: Path) -> None:
        support.needs_known_evidence()
        with umask_zero():
            for name in NAMES:
                write(root, name).chmod(0o644)
            (root / "a").chmod(0o755)
            (root / "a" / "b").chmod(0o755)
        self.root = root
        self.refs = tuple(ItemRef(support.file_id(root / n), n) for n in NAMES)
        self.src = support.source(root, principal_host=HOST)
        self.dir = os.stat(root / "a").st_ino


@pytest.fixture
def local(open_root: Path) -> Local:
    return Local(open_root)


async def test_a_quiet_local_share_says_it_for_every_file(local: Local) -> None:
    support.settle()
    assert await _said(local.src, local.refs) == [True, True]
    assert (await _alone(local.src, local.refs[0])).at_one_moment


def _after_the_file(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    real = local_access.read_node

    def read_node(fd: int, kind: str) -> Any:
        found = real(fd, kind)
        if kind == "file":
            action()
        return found

    monkeypatch.setattr(local_access, "read_node", read_node)


@pytest.mark.parametrize("change", ["entry", "mode"])
async def test_a_directory_that_differs_at_the_last_look(
    local: Local, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Known evidence without the word, and no error."""
    directory = local.root / "a"
    support.settle()

    def differ() -> None:
        support.settle()
        if change == "mode":
            directory.chmod(0o750)
            directory.chmod(0o755)
        else:
            stir(directory)

    _after_the_file(monkeypatch, differ)
    assert await _said(local.src, local.refs) == [False, False]
    assert not (await _alone(local.src, local.refs[0])).at_one_moment


async def test_a_directory_above_the_root_that_moves(
    local: Local, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry made above the share between the read and the look takes the word away, and the
    file is read all the same (``docs/work/M12-120.md`` decision 3)."""
    support.settle()

    def differ() -> None:
        support.settle()
        stir(local.root.parent)

    _after_the_file(monkeypatch, differ)
    evidence = await _alone(local.src, local.refs[0])
    assert not evidence.at_one_moment
    assert evidence.principal_strings()


async def test_what_lies_above_the_test_stands_still(
    local: Local, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process's file in ``/tmp`` does not reach the look (``still_above``)."""
    support.settle()

    def differ() -> None:
        support.settle()
        stir(local.root.parent.parent)

    _after_the_file(monkeypatch, differ)
    assert (await _alone(local.src, local.refs[0])).at_one_moment


async def test_a_read_that_was_not_quiet(local: Local, monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry made during each try of the first read of one directory: the read is taken all the
    same, and nothing moves afterwards."""
    support.settle()
    real = local_access.get_attribute
    stirred: list[None] = []

    def get_attribute(link: str) -> bytes | None:
        if os.stat(link).st_ino == local.dir and len(stirred) < 2:
            stirred.append(None)
            support.settle()
            stir(local.root / "a")
        return real(link)

    monkeypatch.setattr(local_access, "get_attribute", get_attribute)
    assert not (await _alone(local.src, local.refs[0])).at_one_moment
    assert len(stirred) == 2


async def test_a_list_that_changed_under_an_unmoved_ctime(
    local: Local, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the seam: the second read of the directory's list gives another one."""
    support.settle()
    real = local_access.get_attribute
    reads: list[None] = []

    def get_attribute(link: str) -> bytes | None:
        value = real(link)
        if os.stat(link).st_ino == local.dir:
            reads.append(None)
            if len(reads) == 2:
                return b"\x02\x00\x00\x00"
        return value

    monkeypatch.setattr(local_access, "get_attribute", get_attribute)
    assert not (await _alone(local.src, local.refs[0])).at_one_moment
    assert len(reads) == 2


# Over SMB -----------------------------------------------------------------------------------


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"m-{uuid.uuid4().hex[:12]}") as made:
        yield made


def _tree(area: NtArea) -> tuple[ItemRef, ...]:
    area.directory("a")
    area.directory("a/b", GROUP)
    for name in NAMES:
        area.file(name)
    return tuple(ItemRef(area.external_id(n), n) for n in NAMES)


async def test_a_quiet_smb_share_says_it_and_a_second_try_never(
    area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    refs = _tree(area)
    support.settle()
    groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))
    src = area.source()
    assert await _said(src, refs) == [True, True]
    assert (await _alone(src, refs[0])).at_one_moment
    assert groups.confirmed == [True, True]
    groups.before_confirm.append(lambda: stir(area.root / "a"))
    assert await _said(src, refs) == [False, False]
    groups.before_confirm.append(lambda: stir(area.root / "a"))
    assert not (await _alone(src, refs[0])).at_one_moment
    assert groups.confirmed == [True, True, False, False]


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("attempt", ["first try", "second try"])
async def test_a_share_closed_above_and_opened_below_during_a_group(
    engine_url: str,
    tmp_path: Path,
    area: NtArea,
    monkeypatch: pytest.MonkeyPatch,
    handler: str,
    attempt: str,
) -> None:
    """``a`` is closed once it was read and ``a/b`` opened: nobody is let in, and no answer of that
    call says ``at_one_moment``."""
    refs = _tree(area)
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        for ref in refs:
            assert await _sees(rig, ref.external_id, GROUP)
            assert not await _sees(rig, ref.external_id, EVERYONE)
        if handler == "sync":
            for name in NAMES:
                area.writer.file(name, b"synthetic, edited")
        groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))
        inode = os.stat(area.root / "a").st_ino
        calls: list[list[bool]] = []
        done: list[None] = []
        reads: list[None] = []
        real_of = FileShareConnector.permissions_of
        real = smb_facts._described

        async def permissions_of(connector: Any, *args: Any) -> Any:
            calls.append([])
            batch = await real_of(connector, *args)
            calls[-1] = [a.evidence.at_one_moment for a in batch.answers if a.evidence]
            return batch

        def described(*args: Any) -> Any:
            found = real(*args)
            if calls and found[0].index == inode and not done:
                reads.append(None)
                # The second read of ``a`` in one call is the second try's (or its confirmation).
                if attempt == "first try" or groups.confirmed[-1:] == [False]:
                    done.append(None)
                    area.grant("a", GROUP)
                    area.grant("a/b", EVERYONE)
            return found

        if attempt == "second try":
            groups.before_confirm.append(lambda: stir(area.root / "a"))
        monkeypatch.setattr(FileShareConnector, "permissions_of", permissions_of)
        monkeypatch.setattr(smb_facts, "_described", described)
        await (rig.sync() if handler == "sync" else rig.reconcile())
        assert done
        assert calls[0] == [False, False]
        for ref in refs:
            assert not await _sees(rig, ref.external_id, EVERYONE)
        await rig.sync()
        await rig.reconcile()
        for ref in refs:
            assert not await _sees(rig, ref.external_id, EVERYONE)


async def test_a_lost_question_is_put_right_by_the_next_run(
    engine_url: str, tmp_path: Path, area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    area.directory("a")
    for name in ("a/f", "a/g"):
        area.file(name)
    ids = [area.external_id(n) for n in ("a/f", "a/g")]
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        before = [(await rig.asset(ext))[3] for ext in ids]
        for name in ("a/f", "a/g"):
            area.writer.file(name, b"synthetic, edited")
        real = still._attempt
        lost: list[None] = []

        async def attempt(*args: Any) -> Any:
            if not lost:
                lost.append(None)
                raise BackendFailure
            return await real(*args)

        monkeypatch.setattr(still, "_attempt", attempt)
        await rig.sync()
        assert lost
        await rig.reconcile()
        await rig.sync()
        for ext, revision in zip(ids, before, strict=True):
            assert (await rig.asset(ext))[3] != revision
            assert await _sees(rig, ext, EVERYONE)
