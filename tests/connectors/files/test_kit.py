"""The file share passes the connector contract kit (``docs/work/M04-8.md`` criterion 7).

``run_contract`` over a real temporary directory with ``Scenario(..., snapshot=True)``: a pass
observes only the share's present state, so ``replay-present`` takes the place of
``replay-earlier``; the same scenario with ``snapshot=False`` fails with ``replay-earlier``.

Every file is made up front in a staging directory beside the root (the same filesystem) and
moved in by its step, so each external id is known when the scenario is built and no id is reused.
Names: one that is not valid UTF-8 (its title escaped, rule 18) and one of 255 bytes, the longest
a POSIX name may be; a name over the title bound (4096 bytes) cannot occur, nor can a NUL, which
no POSIX name holds. Synthetic files only; every host under ``.test``.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.connectors.files import FileShareConnector
from brain.core.connector_api import Source
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.support import umask_zero

pytestmark = pytest.mark.anyio
HOST = "kit.test"
LIMIT = 100
BAD_NAME = b"bad-\xff.txt"
LONG_NAME = "l" * 251 + ".txt"
STAGED = ("a.txt", "b.txt", "c.txt", "f.txt", "g.txt", "c-again.txt", "big.bin", "bad", "long")


class World:
    """One share root and its staged files; ``ids`` maps a staged name to its external id."""

    def __init__(self, base: Path, name: str) -> None:
        self.root = base / f"{name}-share"
        self.stage = base / f"{name}-stage"
        with umask_zero():
            for directory in (self.root, self.stage):
                directory.mkdir(0o755)
            for staged in STAGED:
                data = b"x" * (2 * LIMIT) if staged == "big.bin" else staged.encode()
                (self.stage / staged).write_bytes(data)
                (self.stage / staged).chmod(0o644)
        self.ids = {n: f"fid:{os.lstat(self.stage / n).st_ino}" for n in STAGED}
        status = os.stat(self.stage / "a.txt")
        # Every file and directory the steps make is the test user's, mode 0644 or 0755.
        self.full = support.open_evidence(HOST, self.stage / "a.txt") | support.open_evidence(
            HOST, self.root
        )
        self.owner = frozenset({f"fs:uid/{HOST}/{status.st_uid}"})

    def source(self) -> Source:
        bare = support.source_with(self.root, {"principal_host": HOST}, limit=LIMIT)
        return support.bare(bare)  # the kit gives the connector its own view

    def bring(self, staged: str, rel: str | bytes) -> None:
        target = os.path.join(os.fsencode(self.root), os.fsencode(rel))
        os.makedirs(os.path.dirname(target), 0o755, exist_ok=True)
        os.rename(self.stage / staged, target)

    def move(self, old: str, new: str) -> None:
        (self.root / new).parent.mkdir(0o755, exist_ok=True)
        os.rename(self.root / old, self.root / new)


def _steps(world: World) -> list[Step]:
    ids = world.ids
    live: dict[str, frozenset[str]] = {}
    big = frozenset({ids["big.bin"]})

    def step(
        name: str, apply: Callable[[], object], expect: dict[str, str], **extra: object
    ) -> Step:
        for item_id, kind in expect.items():
            if kind == "deleted":
                live.pop(item_id, None)
        changed: dict[str, frozenset[str]] = extra.pop("evidence", {})  # type: ignore[assignment]
        live.update(changed)
        # The big file stays too large in every step (discover lists it to the end).
        return Step(
            name,
            apply,
            expect,
            principals=dict(live),
            too_large=big,
            # ``still_gives`` reads no file over the limit (``docs/work/M12-105.md`` decision 3), so
            # the kit may be answered either way for it; the core never asks for one.
            failing=big,
            **extra,  # type: ignore[arg-type]
        )

    first = ("a.txt", "b.txt", "c.txt", "f.txt", "g.txt", "bad", "long", "big.bin")
    below = ("f.txt", "g.txt", "b.txt")

    def add() -> None:
        world.bring("a.txt", "a.txt")
        world.bring("b.txt", "d/b.txt")
        world.bring("c.txt", "c.txt")
        world.bring("f.txt", "e/f.txt")
        world.bring("g.txt", "e/g.txt")
        world.bring("bad", BAD_NAME)
        world.bring("long", LONG_NAME)
        world.bring("big.bin", "big.bin")

    def rewrite() -> None:
        (world.root / "c.txt").write_bytes(b"new content")

    def chmod(rel: str, mode: int) -> Callable[[], None]:
        return lambda: (world.root / rel).chmod(mode)

    def acl_of(value: bytes) -> Callable[[], None]:
        return lambda: set_acl(world.root / "a2.txt", value)

    named_user = f"fs:uid/{HOST}/5004"
    changed_below = {ids[n]: "changed" for n in below}
    return [
        step(
            "add files",
            add,
            {ids[n]: "added" for n in first},
            evidence={ids[n]: world.full for n in first},
        ),
        step("change content", rewrite, {ids["c.txt"]: "changed"}),
        step("rename", lambda: world.move("a.txt", "a2.txt"), {ids["a.txt"]: "renamed"}),
        step("move", lambda: world.move("d/b.txt", "e/b.txt"), {ids["b.txt"]: "renamed"}),
        step(
            "rename a directory", lambda: world.move("e", "e2"), {ids[n]: "renamed" for n in below}
        ),
        step(
            "chmod a file",
            chmod("c.txt", 0o600),
            {ids["c.txt"]: "changed"},
            evidence={ids["c.txt"]: world.owner},
        ),
        step(
            "close a directory",
            chmod("e2", 0o700),
            changed_below,
            evidence={ids[n]: world.owner for n in below},
        ),
        step(
            "open it",
            chmod("e2", 0o755),
            changed_below,
            evidence={ids[n]: world.full for n in below},
        ),
        step(
            "close it again",
            chmod("e2", 0o700),
            changed_below,
            evidence={ids[n]: world.owner for n in below},
        ),
        step(
            "add an ACL entry",
            acl_of(acl(6, 4, 4, mask=4, users=[(5004, 4)])),
            {ids["a.txt"]: "changed"},
            evidence={ids["a.txt"]: world.full | {named_user}},
        ),
        step(
            "remove it",
            acl_of(acl(6, 4, 4)),
            {ids["a.txt"]: "changed"},
            evidence={ids["a.txt"]: world.full},
        ),
        step("delete a file", lambda: os.unlink(world.root / "c.txt"), {ids["c.txt"]: "deleted"}),
        step(
            "delete a directory",
            lambda: shutil.rmtree(world.root / "e2"),
            {ids[n]: "deleted" for n in below},
        ),
        step(
            "re-create a file at an old path",
            lambda: world.bring("c-again.txt", "c.txt"),
            {ids["c-again.txt"]: "added"},
            evidence={ids["c-again.txt"]: world.full},
        ),
        step(
            "leave an item deleted",
            lambda: os.unlink(world.root / "a2.txt"),
            {ids["a.txt"]: "deleted"},
        ),
    ]


def _check_acls(base: Path) -> None:
    if not acl_supported(base):
        pytest.fail("the test filesystem stores no POSIX ACLs (criterion 7 needs them)")


async def test_the_kit_passes_as_a_snapshot_source(open_root: Path) -> None:
    support.needs_known_evidence()
    _check_acls(open_root)
    world = World(open_root.parent, "kit")
    steps = _steps(world)
    given = Scenario(world.source(), steps, snapshot=True, title_of_path=support.title_of_path)
    report = await run_contract(FileShareConnector, given)
    assert report.steps == len(steps) == 15
    assert report.kinds == {"added", "changed", "renamed", "deleted"}
    assert report.too_large >= 1
    assert report.left_deleted >= 1
    assert report.evidence > 0
    assert report.fetched > 0


async def test_without_snapshot_it_fails_replay_earlier(open_root: Path) -> None:
    support.needs_known_evidence()
    _check_acls(open_root)
    world = World(open_root.parent, "earlier")
    scenario = Scenario(
        world.source(), _steps(world), snapshot=False, title_of_path=support.title_of_path
    )
    with pytest.raises(ContractFailure) as raised:
        await run_contract(FileShareConnector, scenario)
    assert str(raised.value).startswith("[replay-earlier]")
