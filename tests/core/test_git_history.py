"""The name of the history of a mirror's branch (M12-108 criteria 1 to 3 and 6): real ``git``
over the local HTTPS stand-in, synthetic repositories."""

from __future__ import annotations

import random
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme

from brain.core.connector_errors import InvalidValue, MirrorFailed
from brain.core.git_calls import GitCall, GitResult
from brain.testing.fake_git import Commit, add_commits
from tests.core.git_history_support import HISTORY, SYNCED, History
from tests.core.git_support import ca, git, subcommand  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
OTHER = "0123456789abcdef" * 2


@pytest.fixture
def rig(ca: trustme.CA, tmp_path: Path) -> Iterator[History]:  # noqa: F811
    with History(tmp_path).serving(ca) as served:
        yield served


async def _orphan(rig: History, branch: str = "main") -> str:
    rig.count += 1
    change = Commit({b"f": f"orphan {rig.count}".encode()}, orphan=True)
    return (await add_commits(rig.repo, [change], branch=branch))[0]


@pytest.mark.parametrize("case", ["nothing", "one", "many", "merge_second_parent"])
async def test_the_name_is_kept(rig: History, case: str) -> None:
    base, _, tip = await rig.build()
    name = await rig.synced_name()
    assert re.fullmatch("[0-9a-f]{32}", name)
    assert rig.refs()[HISTORY + name] == tip
    if case == "one":
        await rig.push()
    elif case == "many":
        await rig.push(200)
    elif case == "merge_second_parent":
        rig.point(base)
        (side,) = await rig.push()
        merged = rig.merge(side, tip)
        assert rig.git("rev-parse", f"{merged}^2") == tip
    head = await rig.sync()
    assert head is not None
    assert await rig.name(head) == name
    # The ref names the head that the name was last confirmed for (M12-114).
    assert rig.names() == [name]
    assert rig.refs()[HISTORY + name] == head
    assert rig.refs()[SYNCED] == head


@pytest.mark.parametrize(
    "case", ["amended", "put_back", "unrelated", "removed", "gone_and_back", "other_without"]
)
async def test_a_new_name(rig: History, case: str) -> None:
    base, middle, tip = await rig.build()
    rig.point(middle, "without")
    await rig.push(branch="without")
    name = await rig.synced_name()
    branches: tuple[str, ...] = ()
    if case == "amended":
        rig.point(middle)
        await rig.push()
    elif case == "put_back":
        rig.point(base)
    elif case == "unrelated":
        await _orphan(rig)
    elif case == "removed":
        await rig.store.remove("r1")
    elif case == "gone_and_back":
        rig.git("update-ref", "-d", "refs/heads/main")
        assert await rig.sync() is None
        assert rig.names() == []
        assert await rig.name(tip) is None
        rig.point(tip)
    else:
        branches = ("without",)
    new = await rig.synced_name(*branches)
    assert new != name
    assert rig.names() == [new]


async def test_put_back_and_forward_again(rig: History) -> None:
    _, middle, tip = await rig.build()
    first = await rig.synced_name()
    rig.point(middle)
    second = await rig.synced_name()
    rig.point(tip)
    third = await rig.synced_name()
    assert first != second
    assert third == second, "the head put back is an ancestor of the one that came again"


async def test_another_branch(rig: History) -> None:
    _, _, tip = await rig.build()
    rig.point(tip, "with")
    await rig.push(branch="with")
    name = await rig.synced_name()
    assert await rig.synced_name("with") == name
    # A, then B, then A again with A's own ref not moved in between: asked of the synced head.
    assert await rig.synced_name() != name
    assert rig.refs()["refs/heads/main"] == tip


async def test_several_branches_have_no_name(rig: History) -> None:
    _, _, tip = await rig.build()
    rig.point(tip, "other")
    name = await rig.synced_name()
    await rig.sync("main", "other")
    assert rig.names() == []
    assert await rig.name(tip) is None
    assert await rig.synced_name() != name


@pytest.mark.parametrize("seed", [1, 2])
async def test_no_used_name_comes_back(rig: History, seed: int) -> None:
    """Criterion 3: the changes in a random order, against every head listed under a name. Some
    are synced by a worker of an earlier release, which lists nothing under a name (M12-114)."""
    await rig.build()
    chooser = random.Random(seed)
    under: dict[str, list[str]] = {}
    order: list[str] = []
    former: str | None = None
    current = "main"
    kinds = ["quiet", "push", "amend", "put_back", "forward", "branch", "with", "merge"]
    kinds += ["unrelated", "removed", "gone", "older_push", "older_amend", "older_quiet"]
    older: str | None = None  # the synced head, where an earlier release installed it
    unnamed = 0
    steps = kinds * 3
    chooser.shuffle(steps)
    seen: list[str] = [rig.git("rev-parse", "main")]
    for step in steps:
        tip = rig.git("rev-parse", current)
        if step.startswith("older"):
            if step == "older_push":
                await rig.push(branch=current)
            elif step == "older_amend" and len(rig.git("rev-list", tip).split()) > 1:
                rig.point(rig.git("rev-parse", f"{tip}~1"), current)
                await rig.push(branch=current)
            if not rig.mirror.exists():
                continue
            older = rig.older_sync(current)
            assert older is not None
            seen.append(older)
            if older != former:
                unnamed += 1
                assert await rig.name(older) is None, step
            continue
        if step == "push":
            await rig.push(branch=current)
        elif step in ("amend", "put_back"):
            history = rig.git("rev-list", "--first-parent", tip).split()
            if len(history) > 1:
                rig.point(history[1], current)
                if step == "amend":
                    await rig.push(branch=current)
        elif step == "forward":
            rig.point(chooser.choice(seen), current)
        elif step in ("branch", "with"):
            current = f"b{len(seen)}"
            rig.point(tip if step == "with" else chooser.choice(seen), current)
            if step == "with":
                await rig.push(branch=current)
        elif step == "merge":
            rig.merge(tip, chooser.choice(seen), current)
        elif step == "unrelated":
            await _orphan(rig, current)
        elif step == "removed":
            await rig.store.remove("r1")
            former = None
        elif step == "gone":
            rig.git("update-ref", "-d", f"refs/heads/{current}")
            assert await rig.sync(current) is None
            former = None
            rig.point(tip, current)
        head = await rig.sync(current)
        assert head is not None
        seen.append(head)
        name = await rig.name(head)
        assert name is not None
        confirmed = older in (None, former)  # else the name's ref is behind ``synced``
        older = None
        kept = former is not None and confirmed and rig.is_ancestor(former, head)
        if kept:
            assert name == order[-1], step
        else:
            assert name not in order, step
            order.append(name)
        under.setdefault(name, []).append(head)
        assert all(rig.is_ancestor(listed, head) for listed in under[name]), step
        former = head
    assert unnamed > 2
    assert len(order) > 5
    assert any(len(set(heads)) > 2 for heads in under.values())


async def test_a_mirror_from_before_gets_a_name_when_nothing_was_pushed(rig: History) -> None:
    _, _, tip = await rig.build()
    first = await rig.synced_name()
    rig.mirror_git("update-ref", "-d", HISTORY + first)
    assert await rig.name(tip) is None
    name = await rig.synced_name()
    assert name != first
    assert rig.refs()[HISTORY + name] == tip


@pytest.mark.parametrize(
    "case", ["two", "not_hex", "short", "long", "upper", "nested", "blob", "tree"]
)
async def test_a_damaged_name_is_none_and_is_replaced(rig: History, case: str) -> None:
    _, _, tip = await rig.build()
    name = await rig.synced_name()
    blob = rig.mirror_git("hash-object", "-w", "--stdin", stdin=b"synthetic")
    bad = {"not_hex": "g" * 32, "short": "a" * 31, "long": "a" * 33, "upper": "A" * 32}
    if case != "two":
        rig.mirror_git("update-ref", "-d", HISTORY + name)
    if case == "two":
        rig.mirror_git("update-ref", HISTORY + OTHER, tip)
    elif case == "nested":
        rig.mirror_git("update-ref", f"{HISTORY}{OTHER}/x", tip)
    elif case in ("blob", "tree"):
        target = blob if case == "blob" else rig.mirror_git("rev-parse", f"{tip}^{{tree}}")
        rig.mirror_git("update-ref", HISTORY + OTHER, target)
    else:
        rig.mirror_git("update-ref", HISTORY + bad[case], tip)
    assert await rig.name(tip) is None
    new = await rig.synced_name()
    assert new not in (name, OTHER)
    assert rig.names() == [new]


async def test_a_name_that_names_no_object(rig: History) -> None:
    """A damaged mirror: nothing is given out, and nothing changes."""
    _, _, tip = await rig.build()
    name = await rig.synced_name()
    (rig.mirror / "refs" / "brain" / "history" / name).write_text("1" * 40 + "\n")
    with pytest.raises(MirrorFailed):
        await rig.name(tip)
    with pytest.raises(MirrorFailed):
        await rig.sync()
    await rig.store.remove("r1")
    assert await rig.synced_name() != name


async def test_a_synced_head_that_is_no_commit(rig: History) -> None:
    await rig.build()
    name = await rig.synced_name()
    blob = rig.mirror_git("hash-object", "-w", "--stdin", stdin=b"synthetic")
    rig.mirror_git("update-ref", SYNCED, blob)
    assert await rig.name(blob) is None
    assert await rig.synced_name() != name
    assert "merge-base" not in rig.runner.subcommands()


async def test_only_the_synced_head_has_a_name(rig: History) -> None:
    _, middle, _ = await rig.build()
    first = await rig.synced_name()
    assert await rig.name(middle) is None
    for bad in ("main", SYNCED, "a" * 39, ""):
        with pytest.raises(InvalidValue):
            await rig.name(bad)
    mirror = await rig.store.open("r1")
    assert mirror is not None
    # A sync before the two calls: the new head and its name.
    (moved,) = await rig.push()
    await rig.sync()
    assert await mirror.synced() == moved
    assert await mirror.history(moved) == first
    # Between them: the head the caller has is not the synced one, and gets no name.
    head = await mirror.synced()
    assert head is not None
    rig.point(middle)
    await rig.push()
    rewritten = await rig.sync()
    assert await mirror.history(head) is None
    # After them: what was given stays the answer for the head it was given for.
    assert rewritten is not None
    second = await mirror.history(rewritten)
    await rig.push()
    assert second is not None
    assert second != first
    assert await rig.sync() != rewritten
    assert await mirror.history(rewritten) is None


async def test_a_sync_while_the_refs_are_read(rig: History) -> None:
    _, middle, tip = await rig.build()
    await rig.synced_name()
    mirror = await rig.store.open("r1")
    assert mirror is not None
    done = False

    async def meanwhile(call: GitCall) -> GitResult | None:
        nonlocal done
        if done or HISTORY not in call.argv:
            return None
        done = True
        result = await rig.runner.inner.run(call)
        rig.point(middle)
        await rig.push()
        await rig.sync()
        return result

    rig.runner.answer = meanwhile
    assert await mirror.history(tip) is None
    assert done


async def test_a_listing_that_pairs_the_old_head_with_the_new_name(rig: History) -> None:
    """Git lists the refs one after another: the first reading gives the old ``synced`` and the
    name of after the sync. The second reading differs, so there is no name."""
    _, _, tip = await rig.build()
    name = await rig.synced_name()
    readings = 0

    async def torn(call: GitCall) -> GitResult | None:
        nonlocal readings
        if subcommand(call) != "for-each-ref" or HISTORY not in call.argv:
            return None
        readings += 1
        if readings > 1:
            return None
        out = f"{tip} commit {HISTORY}{OTHER}\n{tip} commit {SYNCED}\n".encode()
        return GitResult(0, out, False, ("mirror", "git"))

    rig.runner.answer = torn
    assert await rig.name(tip) is None
    rig.runner.answer = None
    assert await rig.name(tip) == name


async def test_the_ref_stays_in_the_mirror(rig: History) -> None:
    await rig.build()
    name = await rig.synced_name()
    await rig.push()
    await rig.sync()
    fetch = next(call for call in rig.runner.calls if subcommand(call) == "fetch")
    assert not any("brain" in str(item) for item in fetch.argv)
    assert "brain" not in rig.git("for-each-ref", "--format=%(refname)")
    mirror = await rig.store.open("r1")
    assert mirror is not None
    assert await mirror.head(name) is None
