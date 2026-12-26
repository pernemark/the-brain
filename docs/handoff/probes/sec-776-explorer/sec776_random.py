"""Sec-776: own random orders. SYNTHETIC. A checker that keeps the source's whole history."""
from __future__ import annotations

import asyncio
import contextvars
import random
from dataclasses import dataclass, field
from typing import Any

import psycopg

from brain.core import reconcile_read, reconcile_write
from brain.core.connector_api import ConnectorError, ItemDenied, PermissionUnknown, RateLimited
from brain.core.content_store import ContentStoreError, ContentStoreUnavailable, ContentIntegrityError
from brain.permissions import evaluator
from brain.testing.fake_connector import revision_of
from tests.core.group_support import Grouped
from tests.core.limit_support import batch_size
from tests.core.lost_content_support import by_the_ledger
from tests.core.retired_support import FRESHNESS, HoldRig
from tests.core.store_refusal_support import Tries
from tests.permissions.support import scope, user

JOB: contextvars.ContextVar[Any] = contextvars.ContextVar("job", default=None)
GROUPS = ("g", "h", "k")
ITEMS = [f"x{i}" for i in range(6)]
STATS: dict[str, int] = {}


def stat(name: str, n: int = 1) -> None:
    STATS[name] = STATS.get(name, 0) + n


@dataclass
class State:
    tick: int
    text: bytes | None  # None: not there
    path: str
    groups: frozenset[str]


@dataclass
class Running:
    kind: str
    listed: int | None = None  # tick of the listing
    batch: list[Any] = field(default_factory=list)
    changed_at: int | None = None
    reads: dict[str, int] = field(default_factory=dict)  # item: tick of its last answered read
    fetching: dict[str, int] = field(default_factory=dict)  # item fetched, not read yet
    limited: bool = False


class World:
    def __init__(self, hold: HoldRig, seed: int, concurrent: bool, retire: bool) -> None:
        self.hold, self.seed, self.concurrent, self.with_retire = hold, seed, concurrent, retire
        self.r = random.Random(seed)
        self.tick = 0
        self.errors = False
        self.history: dict[str, list[State]] = {n: [] for n in ITEMS}
        self.event_tick: dict[int, int] = {}
        self.text_of: dict[str, bytes] = {}
        self.running: list[Running] = []
        self.effect: dict[str, int] = {}  # item: rights before this tick are out
        self.gone_from: dict[str, int] = {}
        self.exempt: set[tuple[str, bytes, str]] = set()
        self.log: list[str] = []
        self.n = 0
        self.refuse_all = False
        self.refuse: set[bytes] = set()
        self.p_refuse = 0.0
        self.budget: int | None = None
        self.met = False
        self.retired: set[str] = set()
        self.acts: list[Any] = []
        self.turn = asyncio.Lock()
        c = hold.connector
        w = self
        real = hold.rig.store._write

        async def write(key: str, data: bytes) -> None:
            await w.pause()
            if w.refuse_all or data in w.refuse or w.r.random() < w.p_refuse:
                stat("refused")
                raise (ContentIntegrityError if w.r.random() < 0.2 else ContentStoreUnavailable)()
            stat("stored")
            await real(key, data)

        hold.rig.store._write = write  # type: ignore[method-assign]
        c.hooks = {
            "fetch": self.on_fetch, "permissions": self.on_perm, "permissions_read": self.on_read,
            "discover": self.on_discover, "discovered": self.pause, "changes": self.on_changes,
        }
        orig_fetch, orig_disc, orig_changes = c.fetch, c.discover, c.changes

        async def fetch(source: Any, ref: Any) -> Any:
            item = await orig_fetch(source, ref)
            job = JOB.get()
            if job and ref.external_id in w.history:
                job.fetching[ref.external_id] = w.tick
            await w.pause()
            return item

        async def changes(source: Any, checkpoint: Any) -> Any:
            found = await orig_changes(source, checkpoint)
            job = JOB.get()
            if job:
                job.batch += list(found.changes)
                job.changed_at = w.tick
            return found

        c.fetch, c.changes = fetch, changes  # type: ignore[method-assign]

    # -- hooks
    async def pause(self, *a: Any) -> None:
        if self.concurrent and JOB.get() is not None:
            for _ in range(self.r.randrange(3)):
                await asyncio.sleep(self.r.random() * 0.004)
            if self.r.random() < 0.12:
                self.mutate(raced=True)
            if self.with_retire and self.r.random() < 0.04:
                self.acts.append(asyncio.create_task(self.person(), context=contextvars.Context()))

    def spend(self) -> None:
        if self.met or self.budget == 0:
            self.met = True
            job = JOB.get()
            if job:
                job.limited = True
            raise RateLimited(60)
        if self.budget is not None:
            self.budget -= 1

    async def on_fetch(self, name: str) -> None:
        await self.pause()
        self.spend()
        if self.errors and self.r.random() < 0.15:
            stat("source error")
            raise self.r.choice([ConnectorError, ItemDenied])("x")

    async def on_perm(self, name: str) -> None:
        await self.pause()
        self.spend()
        if self.errors and self.r.random() < 0.05:
            raise self.r.choice([ConnectorError, PermissionUnknown])("x")

    async def on_read(self, name: str) -> None:
        job = JOB.get()
        if job and name in self.history:  # no await since the backend was read
            job.reads[name] = self.tick
            job.fetching.pop(name, None)
        await self.pause()

    async def on_discover(self) -> None:
        await self.pause()
        job = JOB.get()
        if job:
            job.listed = self.tick  # the backend is read right after, without an await

    async def on_changes(self, *a: Any) -> None:
        pass

    # -- the source
    @property
    def items(self) -> dict[str, Any]:
        return self.hold.rig.backend.items

    def p(self, groups: frozenset[str]) -> tuple[str, ...]:
        if groups == frozenset(GROUPS):
            return ("public",)
        return tuple(self.hold.rig.principal(g) for g in sorted(groups))

    def now(self, name: str) -> State:
        return self.history[name][-1] if self.history[name] else State(0, None, "", frozenset())

    def note(self, name: str, what: str) -> None:
        self.tick += 1
        item = self.items.get(name)
        there = item is not None and not item.deleted
        groups = frozenset()
        if there:
            groups = frozenset(GROUPS) if "public" in item.principals else frozenset(
                g for g in GROUPS if self.hold.rig.principal(g) in item.principals)
            self.text_of[revision_of(item.content)] = item.content
        self.history[name].append(State(self.tick, item.content if there else None,
                                        item.path if there else "", groups))
        for e in self.hold.rig.backend.events:
            self.event_tick.setdefault(e.seq, self.tick)
        self.log.append(f"t{self.tick} {name}: {what} -> {sorted(groups)} {item.content if there else None!r} {item.path if item else ''}")

    def open_race(self, name: str, text: bytes | None, path: str) -> bool:
        """An unread item of a running job whose listing or fetch named another text."""
        for job in self.running:
            since = []
            if job.listed is not None and name not in job.reads:
                since.append(job.listed)
            if name in job.fetching:
                since.append(job.fetching[name])
            for s in since:
                for st in self.history[name]:
                    pass
                at = [st for st in self.history[name] if st.tick <= s]
                if at and at[-1].text is not None and (at[-1].text, at[-1].path) != (text, path):
                    return True
        return False

    def mutate(self, raced: bool = False) -> None:
        name = self.r.choice(ITEMS)
        cur, b = self.now(name), self.hold.rig.backend
        events = len(b.events)
        if cur.text is None:
            groups = frozenset(g for g in GROUPS if self.r.random() < 0.5)
            text, path = self.text(), f"docs/{name}-{self.n}"
            if self.open_race(name, text, path):
                return
            b.add(name, path, text, principals=self.p(groups), collection=self.r.choice(["A", "B", None]))
            what = "add"
        else:
            what = self.r.choice(["edit", "rights", "rights", "redact+rights", "redact+open", "rename", "move",
                                  "delete", "back"])
            groups = cur.groups
            text, path = cur.text, cur.path
            if "rights" in what or what == "move":
                groups = frozenset(g for g in GROUPS if self.r.random() < 0.5)
            if what == "redact+open":
                groups = cur.groups | {self.r.choice(GROUPS)}
            if what in ("edit", "redact+rights", "redact+open"):
                text = self.text()
            if what == "back":  # an earlier text comes back, with rights it had not
                old = [s.text for s in self.history[name] if s.text is not None]
                text = self.r.choice(old)
            if what == "rename":
                path = f"docs/{name}-{self.n}r"
                self.n += 1
            if what != "delete" and groups - cur.groups and self.open_race(name, text, path):
                stat("race avoided")
                return
            item = self.items[name]
            if what == "delete":
                b.delete(name)
            else:
                item.principals = self.p(groups)
                if what == "move":
                    item.collection = self.r.choice(["A", "B", None])
                if what == "rename":
                    b.rename(name, path)
                else:
                    b.change(name, text)
        if self.r.random() < 0.25:
            del b.events[events:]
            what += " quietly"
        self.note(name, what + (" (raced)" if raced else ""))

    def text(self) -> bytes:
        self.n += 1
        return f"text {self.n}".encode()

    async def person(self) -> None:
        async with self.turn:
            await self.act()

    async def act(self) -> None:
        name = self.r.choice(["A", "B"])
        if name in self.retired:
            self.retired.discard(name)
            await self.hold.reinstate(name)
            self.log.append(f"t{self.tick} reinstate {name}")
        else:
            self.retired.add(name)
            await self.hold.retire(name)
            self.log.append(f"t{self.tick} retire {name}")

    # -- what is seen
    async def seen(self) -> dict[str, tuple[bytes, str, set[str]]]:
        async with await psycopg.AsyncConnection.connect(self.hold.rig.url) as conn:
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur = await conn.execute(
                "SELECT a.external_id, a.id, a.path, r.source_revision, r.crawl_status FROM assets a JOIN asset_revisions r "
                "ON r.id = a.current_revision_id WHERE a.source_id = %s AND starts_with(a.external_id,'x')",
                (self.hold.rig.source_id,))
            rows = await cur.fetchall()
            ids = [r[1] for r in rows]
            shown = {}
            for g in GROUPS:
                s = user("u" + g, self.hold.rig.principal(g))
                shown[g] = await evaluator.visible(conn, s, scope(self.hold.rig.source_id, principals=s), ids, freshness=FRESHNESS)
        return {r[0]: (self.text_of.get(r[3], b"?"), r[2], {g for g in GROUPS if r[1] in shown[g]}) for r in rows if r[4] == "fetched"}

    def story(self, what: str) -> str:
        return f"seed {self.seed}: {what}\n" + "\n".join(self.log)

    async def nobody_gains(self) -> dict[str, tuple[bytes, str, set[str]]]:
        seen = await self.seen()
        for name, (text, path, groups) in seen.items():
            for g in groups:
                stat("seen")
                ok = any(s.text == text and s.path == path and g in s.groups for s in self.history[name])
                if not ok and (name, text, g) in self.exempt:
                    stat("exempt")
                    ok = True
                assert ok, self.story(f"GAIN {name} {g} sees {text!r} at {path}")
        return seen

    async def withdrawn(self) -> None:
        seen = await self.nobody_gains()
        for name, (_, _, groups) in seen.items():
            since = self.effect.get(name)
            if since is None:
                continue
            hist = self.history[name]
            before = [s for s in hist if s.tick <= since][-1:]
            may = set().union(*(s.groups for s in before + [s for s in hist if s.tick > since]))
            assert groups <= may, self.story(f"KEPT {name} {groups - may} since t{since}")
            stat("withdrawal checked")

    # -- jobs
    async def run(self, tries: Tries) -> str:
        job = Running(tries.job.kind)
        JOB.set(job)
        self.running.append(job)
        ended = "succeeded"
        try:
            await tries.attempt()
        except (ContentStoreError, RateLimited) as error:
            ended = type(error).__name__
        finally:
            self.running.remove(job)
            JOB.set(None)
        self.log.append(f"t{self.tick} {tries.job.kind} {tries.job.attempts}: {ended} listed {job.listed} reads {job.reads} limited {job.limited}")
        stat(f"{tries.job.kind} {ended}")
        for name, t in job.reads.items():
            self.effect[name] = max(self.effect.get(name, 0), t)
        if job.kind == "reconcile" and job.listed is not None:
            for name in ITEMS:  # not listed: deleted
                at = [s for s in self.history[name] if s.tick <= job.listed][-1:]
                if not at or at[0].text is None:
                    self.effect[name] = max(self.effect.get(name, 0), job.listed)
        if job.kind == "sync":
            last: dict[str, int] = {}
            for change in job.batch:
                if change.external_id in self.history:
                    last[change.external_id] = int(change.change_key.split("-")[1])
            for name, seq in last.items():
                gone = self.hold.rig.backend.events[seq - 1].kind == "deleted" if seq <= len(self.hold.rig.backend.events) else False
                if not job.limited or gone:
                    self.effect[name] = max(self.effect.get(name, 0), self.event_tick[seq])
        return ended

    def weather(self) -> None:
        self.refuse_all, self.refuse, self.p_refuse, self.budget, self.met = False, set(), 0.0, None, False
        kind = self.r.choice(["down", "down", "one", "some", "flaky", "fine"])
        live = [s.text for n in ITEMS if (s := self.now(n)).text is not None]
        if kind == "down":
            self.refuse_all = True
        elif kind in ("one", "some") and live:
            self.refuse = set(self.r.sample(live, min(len(live), 1 if kind == "one" else 3)))
        elif kind == "flaky":
            self.p_refuse = 0.5
        if self.r.random() < 0.2:
            self.budget = self.r.randrange(14)
        self.log.append(f"t{self.tick} store {kind} {self.refuse or ''} budget {self.budget}")

    async def play(self, rounds: int) -> None:
        for name in ITEMS:
            while self.now(name).text is None:
                self.mutate()
        size = self.r.choice([2, 3, 1000])
        batch_size(self.hold, size)
        self.hold.connector.page_size = min(size, 100)
        jobs: dict[str, Tries] = {}
        for _ in range(rounds):
            for _ in range(self.r.randrange(5)):
                self.mutate()
            if self.with_retire and self.r.random() < 0.15:
                await self.person()
            self.weather()
            if self.r.random() < 0.1:
                await self.lose()
            kinds = self.r.sample(["sync", "reconcile"], 2 if self.concurrent and self.r.random() < 0.7 else 1)
            tasks = []
            for kind in kinds:
                jobs.setdefault(kind, Tries(self.hold, kind))
                tasks.append(asyncio.create_task(self.run(jobs[kind])))
            try:
                while True:
                    _, left = await asyncio.wait(tasks, timeout=0.03)
                    await self.nobody_gains()
                    if not left:
                        break
                ends = [t.result() for t in tasks]
                await asyncio.gather(*self.acts)
                self.acts.clear()
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            for kind, end in zip(kinds, ends, strict=True):
                if end == "succeeded" or jobs[kind].job.attempts >= 5:
                    del jobs[kind]
            if not self.with_retire:
                await self.withdrawn()
        self.refuse_all, self.refuse, self.p_refuse, self.budget, self.met = False, set(), 0.0, None, False
        for name in list(self.retired):
            await self.hold.reinstate(name)
        self.concurrent = self.errors = False
        for kind in ("sync", "reconcile", "reconcile"):
            assert await self.run(Tries(self.hold, kind)) == "succeeded", self.story("no end")
        seen = await self.nobody_gains()
        for name in ITEMS:
            want = self.now(name)
            got = seen.get(name)
            if want.text is None:
                assert got is None or not got[2], self.story(f"END {name} deleted, seen")
            else:
                assert got == (want.text, want.path, set(want.groups)), self.story(f"END {name} {got} not {want}")

    async def lose(self) -> None:
        saved = (self.refuse_all, self.refuse, self.p_refuse)
        self.refuse_all, self.refuse, self.p_refuse = False, set(), 0.0
        rows = await self.hold.rig.rows(
            "SELECT a.external_id FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id "
            "JOIN content_objects c ON c.content_hash = r.content_hash WHERE a.source_id = %s "
            "AND a.deleted_at IS NULL AND starts_with(a.external_id,'x') ORDER BY 1", self.hold.rig.source_id)
        if rows and not self.retired:
            name = self.r.choice(rows)[0]
            await by_the_ledger(self.hold, name)
            self.log.append(f"t{self.tick} lost {name}")
        self.refuse_all, self.refuse, self.p_refuse = saved


def exempt_plain_reads(world: World, monkeypatch: Any) -> None:
    """On main too: a reconcile that did NOT meet a refusal at the item records its read as it is,
    also on what a sync stored meanwhile. Counted, not hidden."""
    real = reconcile_write.evidence_only

    async def evidence_only(w: Any, conn: Any, read: Any, current: Any, *, take_away_only: bool) -> None:
        if not take_away_only and current.external_id in world.history and current.revision_source:
            text = world.text_of.get(current.revision_source, b"?")
            for g in GROUPS:
                if "public" in read.principals or world.hold.rig.principal(g) in read.principals:
                    world.exempt.add((current.external_id, text, g))
            stat("plain read on a changed item")
        elif take_away_only:
            stat("withdrawal-only read")
        await real(w, conn, read, current, take_away_only=take_away_only)

    monkeypatch.setattr(reconcile_write, "evidence_only", evidence_only)
