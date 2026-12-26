"""Random orders of refusals, limits, retries, events and other jobs, compared with the source.

SYNTHETIC. ``explore(hold, seed)`` drives the real ``sync`` and ``reconcile`` handlers over a source
that changes between the attempts and, at times, in the middle of a reconcile. The store refuses
some objects or all, and the source limits its requests at times. After every attempt:

* **nobody gains:** who sees an item sees a text and a path that the source gave together with a
  right for them at some moment;
* **what the attempt observed takes effect:** an item that it read, or that an event told it of, is
  seen by nobody who may not see it at the source, and one that is deleted there by nobody.

At the end the store takes everything and the catalog must be the source.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from typing import Any

from brain.core.connector_api import RateLimited
from brain.core.content_store import ContentStoreError
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check
from tests.core.limit_support import SourceLimit
from tests.core.lost_content_support import by_the_ledger
from tests.core.retired_support import HoldRig
from tests.core.store_refusal_support import Refusing, Tries, principals

GROUPS = ("g", "h", "k")
COLLECTIONS = ("A", "B", None)
ITEMS = 7

Shown = tuple[str, bytes]


class Explorer:
    def __init__(self, hold: HoldRig, seed: int) -> None:
        self.hold = hold
        self.seed = seed
        self.random = random.Random(seed)
        self.store = Refusing(hold.rig.store)
        self.limit = SourceLimit(hold)
        self.allowed: set[tuple[str, Shown, str]] = set()
        self.steps: list[str] = []
        self.version = 0
        self.contents: dict[str, bytes] = {}
        self.shown: dict[str, set[Shown]] = {}  # every state of an item so far
        self.untold: set[str] = set()  # their last change came without an event

    # --- the source -------------------------------------------------------------------------------

    @property
    def items(self) -> dict[str, Any]:
        return self.hold.rig.backend.items

    def note(self) -> None:
        """Remember who may see what now."""
        for name, item in self.items.items():
            if not item.deleted:
                self.contents[revision_of(item.content)] = item.content
                shown = (item.path, item.content)
                self.shown.setdefault(name, set()).add(shown)
                for group in self.at_source(name):
                    self.allowed.add((name, shown, group))

    def at_source(self, name: str) -> set[str]:
        item = self.items.get(name)
        if item is None or item.deleted:
            return set()
        if "public" in item.principals:
            return set(GROUPS)
        return {group for group in GROUPS if self.hold.rig.principal(group) in item.principals}

    def new_content(self) -> bytes:
        self.version += 1
        return f"text {self.version}".encode()

    def some_groups(self) -> tuple[str, ...]:
        if self.random.random() < 0.15:
            return principals(self.hold, "public")
        chosen = [group for group in GROUPS if self.random.random() < 0.5]
        return principals(self.hold, *chosen)

    def mutate(self, *, raced: bool = False) -> None:
        """One change at the source. ``raced``: between the listing of a reconcile and its reads,
        which can then give an old text the rights of a new one, with or without a refusal. That is
        no matter of this item ("Out of scope" of its work file), so it is allowed for."""
        backend, name = self.hold.rig.backend, f"x{self.random.randrange(ITEMS)}"
        item = self.items.get(name)
        events = len(backend.events)
        if item is None or item.deleted:
            path = f"docs/{name}-{self.version}"
            groups = self.some_groups()
            backend.add(name, path, self.new_content(), principals=groups, collection="B")
            what = "add"
        else:
            what = self.random.choice(
                ["edit", "grant", "redact and open", "rename", "move", "delete", "grant"]
            )
            if what in ("grant", "redact and open"):
                item.principals = self.some_groups()
            if what == "delete":
                backend.delete(name)
            elif what == "rename":
                self.version += 1
                backend.rename(name, f"docs/{name}-{self.version}")
            else:
                if what == "move":
                    item.collection = self.random.choice(COLLECTIONS)
                backend.change(name, item.content if what == "grant" else self.new_content())
        if self.random.random() < 0.2:  # only a reconcile can see it
            del backend.events[events:]
            self.untold.add(name)
            what += " quietly"
        else:
            self.untold.discard(name)
        self.steps.append(f"{name}: {what} {self.at_source(name)}")
        self.note()
        if raced:
            for shown in self.shown[name]:
                self.allowed |= {(name, shown, group) for group in self.at_source(name)}

    # --- the store and the limit ------------------------------------------------------------------

    def weather(self) -> None:
        kind = self.random.choice(["down", "one", "some", "flaky", "fine"])
        self.store.accept()
        live = [item.content for item in self.items.values() if not item.deleted]
        if kind == "down":
            self.store.everything = True
        elif kind in ("one", "some") and live:
            count = 1 if kind == "one" else 3
            self.store.contents = set(self.random.sample(live, min(count, len(live))))
        elif kind == "flaky":
            self.store.script = [self.random.random() < 0.5 for _ in range(12)]
        budget = self.random.randrange(12) if self.random.random() < 0.25 else None
        self.limit.reset(budget=budget)
        self.steps.append(f"store {kind}, budget {budget}")

    # --- what must hold ---------------------------------------------------------------------------

    async def nobody_gains(self) -> dict[str, set[str]]:
        rows = await self.hold.rig.rows(
            "SELECT a.external_id, a.path, r.source_revision FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL AND starts_with(a.external_id, 'x')",
            self.hold.rig.source_id,
        )
        seen: dict[str, set[str]] = {}
        for name, path, revision in rows:
            seen[name] = {g for g in GROUPS if await self.hold.rig.sees(name, g)}
            shown = (path, self.contents[revision])
            for group in seen[name]:
                assert (name, shown, group) in self.allowed, self.story(f"{name} gained {group}")
        return seen

    def story(self, what: str) -> str:
        return "\n".join([f"seed {self.seed}: {what}", *self.steps])

    async def attempt(self, tries: Tries, between: Callable[[], Awaitable[None]] | None) -> bool:
        """One attempt; whether the job has ended."""
        kind = tries.job.kind
        pending = {event.external_id for event in await self.waiting_events()}
        self.hold.forget_reads()
        ended = "succeeded"
        try:
            if between is None:
                await tries.attempt()
            else:
                await self.interrupted(tries, between)
        except (ContentStoreError, RateLimited) as error:
            ended = type(error).__name__
        self.steps.append(f"{kind} {tries.job.attempts}: {ended}")
        seen = await self.nobody_gains()
        if between is None and ended != "RateLimited":
            read = {name for method, name in self.limit.answered if method == "permissions"}
            if kind == "sync":
                read |= pending - self.untold
            else:
                read |= {name for name in seen if not self.at_source(name)}
                read -= {n for n in read if not self.is_read(n)}
            for name in read & seen.keys():
                assert seen[name] <= self.at_source(name), self.story(f"{name} is not withdrawn")
        return ended == "succeeded" or tries.job.attempts == tries.job.max_attempts

    def is_read(self, name: str) -> bool:
        item = self.items.get(name)
        gone = item is None or item.deleted
        return gone or ("permissions", name) in self.limit.answered

    async def waiting_events(self) -> list[Any]:
        return self.hold.rig.backend.events[int(await self.hold.rig.checkpoint() or 0) :]

    async def interrupted(self, tries: Tries, between: Callable[[], Awaitable[None]]) -> None:
        """The attempt stops at one of its reads while ``between`` runs."""
        method = self.random.choice(["fetch", "permissions"])
        skip, limited = self.random.randrange(4), self.hold.connector.hooks[method]
        calls = 0

        async def hook(name: str) -> None:
            nonlocal calls
            calls += 1
            if calls == skip + 1:
                self.hold.connector.hooks[method] = limited
                self.steps.append(f"in between, at the {method} of {name}")
                await between()
                self.hold.connector.hooks[method] = limited
            await limited(name)

        self.hold.connector.hooks[method] = hook
        try:
            await tries.attempt()
        finally:
            self.hold.connector.hooks[method] = limited

    async def other_sync(self) -> None:
        for _ in range(self.random.randrange(3)):
            self.mutate(raced=True)
        budget, self.limit.budget = self.limit.budget, None
        try:
            await Tries(self.hold, "sync").attempt()
            self.steps.append("other sync: succeeded")
        except (ContentStoreError, RateLimited) as error:
            self.steps.append(f"other sync: {type(error).__name__}")
        self.limit.budget = budget

    async def explore(self, rounds: int) -> None:
        self.note()
        for _ in range(ITEMS):
            self.mutate()
        jobs: dict[str, Tries] = {}
        for _ in range(rounds):
            for _ in range(self.random.randrange(4)):
                self.mutate()
            if self.random.random() < 0.15:
                await self.lose()
            self.weather()
            kind = self.random.choice(["sync", "reconcile", "reconcile"])
            tries = jobs.get(kind) or Tries(self.hold, kind)
            between = (
                self.other_sync if kind == "reconcile" and self.random.random() < 0.3 else None
            )
            jobs[kind] = tries
            if await self.attempt(tries, between):
                del jobs[kind]
        self.store.accept()
        self.limit.reset()
        for kind in ("sync", "reconcile", "reconcile"):
            await Tries(self.hold, kind).succeeds()
        await self.is_the_source()

    async def lose(self) -> None:
        rows = await self.hold.rig.rows(
            "SELECT a.external_id FROM assets a JOIN asset_revisions r "
            "ON r.id = a.current_revision_id JOIN content_objects c "
            "ON c.content_hash = r.content_hash WHERE a.source_id = %s AND a.deleted_at IS NULL "
            "AND starts_with(a.external_id, 'x') ORDER BY 1",
            self.hold.rig.source_id,
        )
        if rows:
            name = self.random.choice(rows)[0]
            self.store.accept()  # the extract job stores too
            await by_the_ledger(self.hold, name)
            self.steps.append(f"{name}: content lost")

    async def is_the_source(self) -> None:
        seen = await self.nobody_gains()
        live = {name for name, item in self.items.items() if not item.deleted and name[0] == "x"}
        assert seen.keys() == live, self.story("other items than at the source")
        for name in live:
            item = self.items[name]
            now = await self.hold.rig.asset(name)
            revision = await self.hold.rig.current_revision(name)
            assert (now[1], revision) == (item.path, (revision_of(item.content), "fetched")), (
                self.story(name)
            )
            assert seen[name] == self.at_source(name), self.story(f"{name} is not seen as given")
        await check(self.hold.rig)


async def explore(hold: HoldRig, seed: int, rounds: int = 12) -> None:
    await Explorer(hold, seed).explore(rounds)
