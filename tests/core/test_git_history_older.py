"""A worker of an earlier release has moved the mirror (M12-114 criteria 4 and 5): real ``git``,
synthetic repositories."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme

from tests.core.git_history_support import HISTORY, SYNCED, History
from tests.core.git_support import ca, git  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]


@pytest.fixture
def rig(ca: trustme.CA, tmp_path: Path) -> Iterator[History]:  # noqa: F811
    with History(tmp_path).serving(ca) as served:
        yield served


async def _rewrite(rig: History) -> None:
    rig.point(rig.git("rev-parse", "main~1"))
    await rig.push()


async def test_no_name_after_each_sync_of_an_older_worker(rig: History) -> None:
    """Red on main: the rewritten head is the synced one already, so the old name went on."""
    await rig.build()
    name = await rig.synced_name()
    await _rewrite(rig)
    head = rig.older_sync()
    assert head is not None
    assert await rig.name(head) is None
    (head,) = await rig.push()
    rig.older_sync()
    assert await rig.name(head) is None
    rig.point(head, "other")
    (other,) = await rig.push(branch="other")
    rig.older_sync("other")
    assert await rig.name(other) is None
    rig.older_sync()
    assert await rig.name(head) is None
    rig.older_sync()  # quiet
    assert await rig.name(head) is None
    assert rig.names() == [name]
    assert await rig.synced_name() != name
    assert rig.refs()[HISTORY + rig.names()[0]] == head


@pytest.mark.parametrize("case", ["rewrite", "push", "rewrite_then_push"])
async def test_the_next_sync_gives_a_new_name(rig: History, case: str) -> None:
    await rig.build()
    name = await rig.synced_name()
    if case != "push":
        await _rewrite(rig)
        rig.older_sync()
    if case != "rewrite":
        await rig.push()
        if case == "push":
            rig.older_sync()
    head = await rig.sync()
    assert head is not None
    new = await rig.name(head)
    assert new is not None
    assert new != name
    assert rig.refs()[HISTORY + new] == head


async def test_a_mirror_of_the_release_before(rig: History) -> None:
    """A mirror from M12-108 keeps its ref at the head at which the name was given: once it was
    pushed to, it gets a new name once, and that one is kept."""
    tip = (await rig.build())[-1]
    name = await rig.synced_name()
    assert await rig.synced_name() == name  # not pushed to: the two are equal
    (pushed,) = await rig.push()
    await rig.sync()
    rig.mirror_git("update-ref", HISTORY + name, tip)  # as M12-108 left it
    assert rig.refs()[SYNCED] == pushed
    assert await rig.name(pushed) is None
    new = await rig.synced_name()
    assert new != name
    await rig.push()
    assert await rig.synced_name() == new
