"""Random walks with rights of two and three levels, each read by its own request, and any change
between them (``docs/work/M12-104.md`` criterion 6). SYNTHETIC FIXTURES.

The source takes a step before any call and between any two levels of a read: one level is changed,
or the content. Between two levels it also does what an administrator does who keeps a secret: a
level that was read is closed first, and then one that is not yet read is opened. An item is also
renamed, or deleted and made anew under its id. The ledger holds what every level said after every
step, so it knows who had an item at some moment of a run. Some items are without content, too
large or not to be had: their path is what is seen. Nobody sees a path that is newer than the last
moment at which he had the item, and nobody sees a path under which he never had it
(``docs/work/M12-118.md``): the source is asked for the path after the read of the permissions.

After a run nobody else sees an item, but in the two accepted cases, which are checked one by one
and counted:

* **reopened:** two reads in a row name him, and a level was closed to him after the first read of
  that level and opened again before the second (decision 1; no item moves here);
* **at rest:** the evidence in force before the run names him, and the content is one that he had
  already (decision 3).
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import random
from collections import Counter
from typing import Any

import psycopg
import pytest

from brain.core import content_confirm, group_size_calc
from brain.core.connector_api import ConnectorError, ItemTooLarge, RateLimited
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from tests.core.engine_support import Rig, make_rig
from tests.core.levels_support import (
    KINDS,
    LayeredCallless,
    Levelled,
    answers,
    in_all,
    levels_of,
    publish,
    refuse,
    set_level,
    set_levels,
)
from tests.permissions.support import scope, user

pytestmark = pytest.mark.anyio

USERS = ("g1", "g2", "g3", "z")
LEVELS = (("g1", "g2", "g3"), ("g1",), ("g2",), ("g1", "g2"), ("*",), ("*",), ())
STEPS = 14  # of the source in one run, at most
EACH = 8
NO_TEXT = "@"  # before the path: what is seen of an item without content

Read = dict[int, int]  # level to the version of the source at which it was read


class Samples(list[tuple[str, int]]):
    """What :class:`Levelled` samples, with the version of the source at that moment."""

    def __init__(self, walk: Walk) -> None:
        super().__init__()
        self.walk = walk

    def append(self, sample: tuple[str, int]) -> None:
        name, level = sample
        reads = self.walk.reads.setdefault(name, [])
        if level == 0:
            reads.append({})
        reads[-1][level] = len(self.walk.history) - 1


class Walk:
    def __init__(self, rig: Rig, seed: int, textless: bool) -> None:
        self.rig, self.random = rig, random.Random(seed)
        self.textless = textless
        self.connector: Any = rig.connector
        assert isinstance(self.connector, Levelled)
        self.names = [f"i{n}" for n in range(3 if seed % 2 else 1)]
        self.depth = 2 + seed % 2
        self.history: list[dict[str, tuple[frozenset[str], ...]]] = []
        self.remade: set[str] = set()  # deleted and made anew
        self.synced = 0  # events that a sync has surely read
        self.given: set[tuple[str, str, str]] = set()  # (item, hash of a text, user)
        self.in_play: dict[str, set[str]] = {}  # the paths of each item that a run could meet
        self.reads: dict[str, list[Read]] = {}  # of the run
        self.steps, self.busy, self.faults, self.writes = 0, 0.0, 0.0, 0
        self.counted: Counter[str] = Counter()
        self.reader: psycopg.AsyncConnection[Any] | None = None
        for name in self.names:
            rig.add(name, self.text())
            set_levels(rig, name, *(self.level() for _ in range(self.depth)))
        for name in self.names:
            if textless and self.random.random() < 0.4:
                self.lose_text(name)
        self.note()
        self.connector.sampled = Samples(self)
        for hook in ("discover", "changes", "permissions_read", "discovered"):
            self.connector.hooks[hook] = self.between(fails=False)
        self.connector.hooks["level"] = self.inside_a_read()
        for hook in ("fetch", "permissions", "gives"):
            self.connector.hooks[hook] = self.between(fails=True)

    # --- the source -------------------------------------------------------------------------

    def text(self) -> bytes:
        self.writes += 1
        return b"text %d" % self.writes

    def path(self, name: str) -> str:
        self.writes += 1
        return f"docs/{name}-{self.writes}.txt"

    def lose_text(self, name: str) -> None:
        refuse(self.rig, name, self.random.choice([ItemTooLarge, ConnectorError]))

    def level(self) -> str | list[str]:
        names = self.random.choice(LEVELS)
        return "*" if names == ("*",) else list(names)

    def has(self, version: int, name: str, level: int, u: str) -> bool:
        rights = self.history[version][name][level]
        return "public" in rights or self.rig.principal(u) in rights

    def readers(self, version: int, name: str) -> set[str]:
        rights = in_all(self.history[version][name])
        if "public" in rights:
            return set(USERS)
        return {u for u in USERS if self.rig.principal(u) in rights}

    def note(self) -> None:
        held = levels_of(self.rig)
        self.history.append({n: tuple(frozenset(level) for level in held[n]) for n in self.names})
        for name in self.names:
            self.in_play.setdefault(name, set()).add(self.rig.backend.items[name].path)
            digest = hashlib.sha256(self.rig.backend.items[name].content).hexdigest()
            for u in self.readers(len(self.history) - 1, name):
                path = self.rig.backend.items[name].path
                self.given.update([(name, digest, u), (name, NO_TEXT + path, u)])

    def step(self) -> None:
        name = self.random.choice(self.names)
        x = self.random.random()
        if self.textless and x > 0.97:  # its content is not to be had any more, or is again
            if self.connector.fail_fetch.pop(name, None) is None:
                self.lose_text(name)
        elif x < 0.08:  # somebody is taken out, and then the name changes
            if self.textless:
                number = self.random.randrange(self.depth)
                set_level(self.rig, name, number, self.random.choice([["g1"], ["g2"]]))
                self.note()
            self.rig.backend.rename(name, self.path(name))
        elif x < 0.11:  # deleted, and another item under the same id
            backend = self.rig.backend
            backend.delete(name)
            backend.add(name, self.path(name), self.text(), principals=[])
            publish(self.rig, name)
            self.remade.add(name)
        elif x < 0.3:  # a level is put back to what it was a few steps ago
            number = self.random.randrange(self.depth)
            old = self.history[max(0, len(self.history) - self.random.randrange(2, 7))]
            levels_of(self.rig)[name][number] = set(old[name][number])
            publish(self.rig, name)
        elif x < 0.8:
            number = self.random.randrange(self.depth)
            names = self.random.choice(LEVELS)
            set_level(self.rig, name, number, "*" if names == ("*",) else list(names))
        else:
            self.rig.backend.change(name, self.text())
        self.note()

    def close_then_open(self, name: str) -> None:
        """Within a read of ``name``: close a level that it has read, open one that it has not."""
        read = len(self.reads[name][-1])
        closed = self.random.choice([["g1"], ["g2"], ["g1", "g2"], []])
        set_level(self.rig, name, self.random.randrange(read), closed)
        self.note()
        set_level(self.rig, name, self.random.randrange(read, self.depth), "*")
        self.note()

    def inside_a_read(self) -> Any:
        other = self.between(fails=False)

        async def happen(name: str) -> None:
            if self.steps and self.random.random() < self.busy:
                self.steps -= 1
                self.close_then_open(name)
            await other(name)

        return happen

    def between(self, *, fails: bool) -> Any:
        async def happen(*args: Any) -> None:
            while self.steps and self.random.random() < self.busy:
                self.steps -= 1
                self.step()
            if fails:
                x = self.random.random()
                if x < self.faults:
                    raise RateLimited(1)
                if x < 2 * self.faults:
                    raise ConnectorError("synthetic")

        return happen

    # --- what the platform shows ------------------------------------------------------------

    async def query(self, text: str, *params: Any) -> list[tuple[Any, ...]]:
        if self.reader is None:
            self.reader = await psycopg.AsyncConnection.connect(self.rig.url, autocommit=True)
        cursor = await self.reader.execute(text.encode(), params)
        return [tuple(row) for row in await cursor.fetchall()]

    async def seen(self) -> dict[tuple[str, str], str]:
        """(item, user) to the hash of the text that the user sees, or ``NO_TEXT`` and its path."""
        rows = await self.query(
            "SELECT a.external_id, a.id, COALESCE(r.content_hash, '@' || a.path) FROM assets a "
            "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL",
            self.rig.source_id,
        )
        assert self.reader is not None
        found: dict[tuple[str, str], str] = {}
        for u in USERS:
            subject = user(u, self.rig.principal(u))
            visible = await evaluator.visible(
                self.reader,
                subject,
                scope(self.rig.source_id, principals=subject),
                [asset_id for _, asset_id, _ in rows],
                freshness=Freshness(30 * 86_400),
            )
            found.update({(n, u): digest for n, asset_id, digest in rows if asset_id in visible})
        return found

    async def named(self) -> set[tuple[str, str]]:
        """(item, user) of the ``known`` evidence in force."""
        rows = await self.query(
            "SELECT a.external_id, e.principals FROM assets a JOIN permission_evidence e "
            "ON e.id = a.current_evidence_id WHERE a.source_id = %s AND e.status = 'known'",
            self.rig.source_id,
        )
        return {
            (name, u)
            for name, held in rows
            for u in USERS
            if "public" in held or self.rig.principal(u) in held
        }

    def reopened(self, name: str, u: str) -> bool:
        reads = self.reads.get(name, [])
        for first, second in itertools.pairwise(reads):
            if len(first) < self.depth or len(second) < self.depth:
                continue
            in_both = all(
                self.has(first[k], name, k, u) and self.has(second[k], name, k, u)
                for k in range(self.depth)
            )
            if in_both and any(
                not self.has(version, name, k, u)
                for k in range(self.depth)
                for version in range(first[k], second[k])
            ):
                return True
        return False

    def unanswered(self, name: str) -> bool:
        """Whether the run could be given a no about ``name``, an item without text: it met more
        than one path of it, or its ``fetch`` names nothing (``docs/work/M12-118.md``)."""
        if name not in self.connector.fail_fetch:
            return False
        error = type(self.connector.fail_fetch[name])
        return len(self.in_play[name]) > 1 or not answers(self.rig, error)

    # --- the runs ---------------------------------------------------------------------------

    async def run(self, kind: str, busy: float, faults: float) -> None:
        start = len(self.history) - 1
        before, named = await self.seen(), await self.named()
        # the paths a run can meet: the source's, the stored ones and those of its events
        self.in_play = {n: {self.rig.backend.items[n].path} for n in self.names}
        for name, path in await self.query(
            "SELECT external_id, path FROM assets WHERE source_id = %s", self.rig.source_id
        ):
            self.in_play[name].add(path)
        for event in self.rig.backend.events[self.synced :]:
            if event.external_id in self.in_play:
                self.in_play[event.external_id].add(event.path)
        self.reads = {}
        self.busy, self.faults, self.steps = busy, faults, STEPS
        try:
            with contextlib.suppress(RateLimited):
                await (self.rig.sync() if kind == "sync" else self.rig.reconcile())
                if kind == "sync" and not faults:
                    self.synced = len(self.rig.backend.events)
        finally:
            self.busy, self.faults = 0.0, 0.0
        moments = range(start, len(self.history))
        now = await self.seen()
        self.counted["textless seen"] += sum(d.startswith(NO_TEXT) for d in now.values())
        self.counted["withheld"] += sum(
            self.unanswered(n) and not any(item == n for item, _ in now)
            for n in self.names
            if self.readers(len(self.history) - 1, n)
        )
        for (name, u), digest in now.items():
            had = any(u in self.readers(v, name) for v in moments)
            given = (name, digest, u) in self.given  # of an item without text, its path
            if had and given:
                continue
            if (name, u) in named and given:
                self.counted["at rest"] += name in self.reads
                continue
            assert self.reopened(name, u), (
                f"{kind}: {u} sees {name}, which he did not have during the run"
            )
            self.counted["reopened"] += 1
            self.given.add((name, digest, u))
        if faults:
            return
        for name, u in before:
            # a deleted text is not brought back by an item without content (M12-100)
            if name in self.remade and name in self.connector.fail_fetch:
                continue
            if self.unanswered(name):
                self.counted["unanswered"] += 1
                continue
            if all(u in self.readers(v, name) for v in moments):
                assert (name, u) in now, f"{kind}: {u} no longer sees {name}, which he had"

    async def at_rest(self) -> None:
        # content that was held and cannot be had again holds its item back: all can be had here
        self.connector.fail_fetch.clear()
        for name in self.names:  # an event names each again
            self.rig.backend.change(name, self.rig.backend.items[name].content)
        for kind in ("sync", "reconcile", "reconcile"):
            await self.run(kind, 0.0, 0.0)
        last = len(self.history) - 1
        want = {(n, u) for n in self.names for u in self.readers(last, n)}
        assert set(await self.seen()) == want, "at rest"


@pytest.mark.parametrize("textless", [False, True], ids=["text", "textless"])
@pytest.mark.parametrize("part", range(3))
@pytest.mark.parametrize("kind", KINDS, ids=lambda kind: kind.__name__.lower())
async def test_nobody_sees_what_he_never_had(
    engine_url: str,
    monkeypatch: pytest.MonkeyPatch,
    kind: type[Levelled],
    part: int,
    textless: bool,
) -> None:
    counted: Counter[str] = Counter()
    for seed in range(part * EACH, (part + 1) * EACH):
        size = (1, 3, 50)[seed % 3]
        for module in (content_confirm, group_size_calc):
            monkeypatch.setattr(module, "MOST", size)
        async with make_rig(engine_url, connector_cls=kind) as rig:  # type: ignore[arg-type]
            walk = Walk(rig, seed, textless)
            try:
                for _ in range(walk.random.randrange(4, 9)):
                    run = walk.random.choice(["sync", "reconcile"])
                    busy = walk.random.choice([0.2, 0.35, 0.5, 0.65])
                    await walk.run(run, busy, walk.random.choice([0.0, 0.0, 0.03]))
                    for _ in range(walk.random.randrange(0, 3)):
                        walk.step()
                await walk.at_rest()
                counted += walk.counted
            except AssertionError as error:
                raise AssertionError(f"seed {seed}: {error}") from error
            finally:
                if walk.reader is not None:
                    await walk.reader.close()
    print(f"accepted cases, {kind.__name__}, part {part}: {dict(counted)}")
    # without the call a textless item that is renamed every time is rightly shown to nobody
    withheld = kind is LayeredCallless and counted["withheld"] > 0
    assert counted["textless seen"] or withheld or not textless
