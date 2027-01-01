"""A source that changes between any two calls, and a ledger of whom it gave which text, path,
title and link (``docs/work/M12-100.md`` criterion 12 and amendment 3, point 16). SYNTHETIC
FIXTURES.

The ledger is written after every step of the source: whoever may read an item then has been given
its text and its path. :meth:`Walk.after_write` holds the platform to it, at every call of a run and
after it, an older revision asked by its name included. :meth:`Walk.after_run` holds the run to its
own reads, and :meth:`Walk.at_rest` to the
source once it is quiet.

Title and link change at the same revision too. They are held to the ledger **only for a connector
without ``still_gives``**, and only when a write changes what a row shows: a yes of
``still_gives`` says nothing of them, and an item at rest is not asked of them (amendment 3,
point 15: the two accepted exceptions).
"""

from __future__ import annotations

import contextlib
import hashlib
import random
from typing import Any

import psycopg
import pytest

from brain.core import content_confirm, group_size_calc
from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    RateLimited,
)
from brain.permissions import evaluator, revision_facts
from brain.permissions.permission_policy import Freshness
from brain.testing import fake_backend, fake_connector
from tests.core.confirm_support import Calling, Callless
from tests.core.engine_support import Rig, make_rig
from tests.core.levels_support import refuse
from tests.permissions.support import scope, user

USERS = ("g1", "g2", "g3", "z")
STEPS = 12  # of the source in one run, at most
RIGHTS: tuple[tuple[str, ...], ...] = (
    ("g1",),
    ("g2",),
    ("g1", "g2"),
    ("g1", "g2", "g3"),
    ("public",),
    ("public",),
    (),
)


class Walk:
    def __init__(self, rig: Rig, seed: int, copy: bool) -> None:
        self.rig, self.backend, self.copy = rig, rig.backend, copy
        self.random = random.Random(seed)
        self.names = [f"i{n}" for n in range(4 if seed % 2 else 1)]
        self.reuse = isinstance(rig.connector, Callless) and seed % 5 == 2
        self.reused = False
        self.reused_names: set[str] = set()
        self.writes = 0
        self.texts: dict[str, list[bytes]] = {}
        self.given: set[tuple[str, str, str]] = set()  # (item, hash of a text, user)
        self.given_paths: set[tuple[str, str, str]] = set()
        self.given_titles: set[tuple[str, str | None, str]] = set()
        self.given_links: set[tuple[str, str, str]] = set()
        self.labelled = isinstance(rig.connector, Callless)
        self.shown: dict[str, tuple[Any, ...]] = {}  # text, path, title and link of each row
        self.steps = 0  # that the source may still take in this run
        self.busy = 0.0  # how often the source takes a step before a call
        self.faults = 0.0
        self.running = ""
        self.nested = False
        # of the outermost run
        self.reads: dict[str, list[frozenset[str]]] = {}
        self.off: set[str] = set()  # answered deleted or denied, and not read since
        self.never_off: set[str] = set()
        self.unclear = False  # a failed read, or a run inside this one
        self.checked: list[tuple[Any, ...]] = []
        self.reader: psycopg.AsyncConnection[Any] | None = None  # one for all the walk asks
        self.named_before: dict[str, tuple[Any, ...]] = {}
        for name in self.names:
            self.create(name)
        self.hook()

    # --- the source -------------------------------------------------------------------------

    def principals(self, rights: tuple[str, ...]) -> list[str]:
        return [right if right == "public" else self.rig.principal(right) for right in rights]

    def text(self) -> bytes:
        self.writes += 1
        return b"text %d" % self.writes

    def create(self, name: str) -> None:
        content = self.text()
        self.writes += 1
        self.backend.add(
            name,
            f"docs/{name}-{self.writes}.txt",
            content,
            principals=self.principals(self.random.choice(RIGHTS)),
        )
        self.backend.denied.discard(name)
        self.texts[name] = [content]
        self.note()

    def readers(self, name: str) -> set[str]:
        item = self.backend.items.get(name)
        if item is None or item.deleted or name in self.backend.denied:
            return set()
        if "public" in item.principals:
            return set(USERS)
        return {u for u in USERS if self.rig.principal(u) in item.principals}

    def note(self) -> None:
        for name, item in self.backend.items.items():
            digest = hashlib.sha256(item.content).hexdigest()
            for u in self.readers(name):
                self.given.add((name, digest, u))
                self.given_paths.add((name, item.path, u))
                title, link = self.labels(name, item.path)
                self.given_titles.add((name, title or None, u))
                self.given_links.add((name, link, u))

    def labels(self, name: str, path: str) -> tuple[str, str]:
        connector: Any = self.rig.connector
        return (
            connector.titles.get(name, path.rsplit("/", 1)[-1]),
            connector.links.get(name, f"https://example.invalid/items/{name}"),
        )

    def write_any(self, name: str) -> None:
        self.write(name, self.text())

    def relabel(self, name: str) -> None:
        """Another title or link at the same revision, with an event."""
        connector: Any = self.rig.connector
        self.writes += 1
        choice = self.random.random()
        if choice < 0.4:
            connector.titles[name] = f"title {self.writes}"
        elif choice < 0.6:
            connector.titles[name] = ""
        else:
            connector.links[name] = f"https://example.invalid/at/{self.writes}"
        self.backend.change(name, self.backend.items[name].content)

    def write(self, name: str, content: bytes) -> None:
        self.backend.change(name, content)
        self.texts[name].append(content)

    def rights(self, name: str, rights: tuple[str, ...]) -> None:
        self.backend.set_permissions(name, self.principals(rights))

    def step(self) -> None:
        r = self.random
        name = r.choice(self.names)
        item = self.backend.items.get(name)
        if item is None or item.deleted:
            if r.random() < 0.6:
                self.create(name)
            return
        if r.random() < 0.3:  # closed, then changed; or changed back, then opened
            change = self.write_any if r.random() < 0.5 else self.relabel
            if r.random() < 0.5:
                self.rights(name, ("g1",))
                self.note()
                change(name)
            else:
                change(name)
                self.note()
                self.rights(name, r.choice([("g1", "g2", "g3"), ("public",)]))
            self.note()
            return
        k = r.random()
        if k < 0.34:
            if r.random() < 0.12 and len(self.texts[name]) > 1:
                self.write(name, r.choice(self.texts[name]))  # a text comes back
            elif self.reuse and r.random() < 0.3:  # another text under the same revision
                self.reused = True
                self.reused_names.add(name)
                self.writes += 1
                self.write(name, item.content.split(b"#")[0] + b"#%d" % self.writes)
            else:
                self.write(name, self.text())
        elif k < 0.42:
            self.writes += 1
            self.backend.rename(name, f"docs/{name}-{self.writes}.txt")
        elif k < 0.80:
            self.rights(name, r.choice(RIGHTS))
        elif k < 0.86:
            self.backend.delete(name)
        elif k < 0.91:
            self.backend.denied ^= {name}
        elif k < 0.95:
            if self.rig.connector.fail_fetch.pop(name, None) is None:
                refuse(self.rig, name, ItemTooLarge)
            self.backend.change(name, item.content)
        else:
            self.backend.change(name, item.content)
        if 0.34 <= k < 0.8 and r.random() < 0.3 and not item.deleted:
            self.backend.change(name, item.content)  # with an event
        self.note()

    # --- the calls --------------------------------------------------------------------------

    def hook(self) -> None:
        connector = self.rig.connector
        for name in ("discover", "discovered", "changes", "permissions_read"):
            connector.hooks[name] = self.between(name, fails=False)
        for name in ("fetch", "permissions", "gives"):
            connector.hooks[name] = self.between(name, fails=True)
        fetch, permissions = connector.fetch, connector.permissions

        async def fetched(source: Any, ref: Any) -> Any:
            self.relabel_for(ref.external_id, ("g1",))
            try:
                return await fetch(source, ref)
            except (ItemGone, ItemDenied):
                self.answered_off(ref.external_id)
                raise

        async def read(source: Any, ref: Any) -> Any:
            self.relabel_for(ref.external_id, ("g1", "g2", "g3"))
            try:
                evidence = await permissions(source, ref)
            except RateLimited:
                raise
            except ItemDenied:
                self.answered_off(ref.external_id)
                raise
            except ConnectorError:
                self.unclear = True
                raise
            if not self.nested:
                self.off.discard(ref.external_id)
                named = frozenset(evidence.principal_strings())
                self.reads.setdefault(ref.external_id, []).append(named)
            return evidence

        connector.fetch = fetched  # type: ignore[method-assign, assignment]
        connector.permissions = read  # type: ignore[method-assign, assignment]

    def relabel_for(self, name: str, rights: tuple[str, ...]) -> None:
        """Around an item's reads: the next title or link, to those of ``rights``. Before a
        ``fetch`` to one reader alone and before the permission read to all, so what was fetched
        is a title or link that the others were not given.
        """
        item = self.backend.items.get(name)
        live = item is not None and not item.deleted
        if live and self.labelled and self.steps and self.random.random() < self.busy / 2:
            self.steps -= 1
            self.rights(name, ("g1",))
            self.note()
            self.relabel(name)
            self.note()
            if rights != ("g1",):
                self.rights(name, rights)
                self.note()

    def answered_off(self, name: str) -> None:
        if not self.nested:
            self.off.add(name)
            self.never_off.discard(name)

    def between(self, name: str, *, fails: bool) -> Any:
        async def happen(*args: Any) -> None:
            while self.steps and self.random.random() < self.busy:
                self.steps -= 1
                self.step()
            if name == "changes" and not self.nested:  # a deletion that the sync replays
                at = 0 if args[0] is None else self.rig.connector.position(args[0])
                self.never_off -= {  # after the steps: the batch holds those too
                    e.external_id for e in self.backend.events[at:] if e.kind == "deleted"
                }
            await self.after_write()
            if self.running == "reconcile" and not self.nested and self.random.random() < 0.04:
                await self.inside()
            if fails and not self.nested:
                x = self.random.random()
                if x < self.faults:
                    raise RateLimited(1)
                if x < 2 * self.faults:
                    self.unclear = True
                    raise ConnectorError("synthetic")

        return happen

    async def inside(self) -> None:
        """A sync while the reconcile runs."""
        self.nested = self.unclear = True
        try:
            with contextlib.suppress(RateLimited):
                await self.rig.sync()
        finally:
            self.nested = False

    # --- the runs ---------------------------------------------------------------------------

    async def run(self, kind: str, busy: float, faults: float) -> None:
        seen = await self.seen()
        self.named_before = await self.stored_names()
        self.reads, self.off, self.unclear = {}, set(), False
        self.never_off = {n for n in self.names if self.readers(n)}
        if self.copy:  # ``fetch`` answers from what the source held when the run began
            self.rig.connector.lagging = {n: i.content for n, i in self.backend.items.items()}
        self.busy, self.faults, self.running = busy, faults, kind
        self.steps = STEPS  # a source that never rests would keep a sync running
        try:
            with contextlib.suppress(RateLimited):
                await (self.rig.sync() if kind == "sync" else self.rig.reconcile())
        finally:
            self.busy, self.faults, self.running = 0.0, 0.0, ""
        await self.after_write()
        await self.after_run(seen)

    async def connection(self) -> psycopg.AsyncConnection[Any]:
        """The walk asks many thousand times: a connection for each would be half its time."""
        if self.reader is None:
            self.reader = await psycopg.AsyncConnection.connect(self.rig.url, autocommit=True)
        return self.reader

    async def query(self, text: str, *params: Any) -> list[tuple[Any, ...]]:
        cursor = await (await self.connection()).execute(text.encode(), params)
        return [tuple(row) for row in await cursor.fetchall()]

    async def close(self) -> None:
        if self.reader is not None:
            await self.reader.close()

    async def rows(self) -> list[tuple[str, Any, str, str | None]]:
        return await self.query(
            "SELECT a.external_id, a.id, a.path, r.content_hash FROM assets a "
            "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL",
            self.rig.source_id,
        )

    async def seen(self) -> dict[tuple[str, str], tuple[str, str | None]]:
        """(item, user) to the path and text hash of what that user sees."""
        found: dict[tuple[str, str], tuple[str, str | None]] = {}
        rows = await self.rows()
        conn = await self.connection()
        for u in USERS:
            subject = user(u, self.rig.principal(u))
            visible = await evaluator.visible(
                conn,
                subject,
                scope(self.rig.source_id, principals=subject),
                [asset_id for _, asset_id, _, _ in rows],
                freshness=Freshness(30 * 86_400),
            )
            for name, asset_id, path, digest in rows:
                if asset_id in visible:
                    found[name, u] = path, digest
        return found

    async def after_write(self) -> None:
        state = await self.query(
            "SELECT id, path, deleted_at, current_revision_id, current_evidence_id, title, "
            "canonical_url FROM assets "
            "WHERE source_id = %s ORDER BY id",
            self.rig.source_id,
        )
        if state == self.checked:
            return  # the ledger only grows: what passed still passes
        for (name, u), (path, digest) in (await self.seen()).items():
            if digest is not None:
                assert (name, digest, u) in self.given, (
                    f"{u} sees a text of {name} never given to him"
                )
            assert (name, path, u) in self.given_paths, f"{u} sees a path never given: {path}"
        await self.textless_labels_shown()
        if self.labelled:
            await self.labels_shown()
        await self.by_name()
        self.checked = state

    async def labels_shown(self) -> None:
        """Whoever sees a row that a write has changed was given its title and its link."""
        rows = await self.query(
            "SELECT a.external_id, r.content_hash, a.path, a.title, a.canonical_url "
            "FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL AND r.content_hash IS NOT NULL",
            self.rig.source_id,
        )
        seen = await self.seen()
        for name, *shown in rows:
            if self.shown.get(name) == tuple(shown):
                continue
            _, _, title, link = shown
            for u in (u for item, u in seen if item == name):
                assert (name, title, u) in self.given_titles, f"{u} sees a title never given"
                assert (name, link, u) in self.given_links, f"{u} sees a link never given"
            self.shown[name] = tuple(shown)

    async def textless_labels_shown(self) -> None:
        """Of a row without text, whoever sees it was given the title and link it shows
        (``docs/work/M12-118.md``): with ``still_gives`` too, as its name is what is asked."""
        rows = await self.query(
            "SELECT a.external_id, a.title, a.canonical_url FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL AND r.content_hash IS NULL",
            self.rig.source_id,
        )
        seen = await self.seen()
        for name, title, link in rows:
            for u in (u for item, u in seen if item == name):
                if title:
                    assert (name, title, u) in self.given_titles, f"{u} sees a title never given"
                if link:
                    assert (name, link, u) in self.given_links, f"{u} sees a link never given"

    async def by_name(self) -> None:
        """An older revision is read by its name by nobody who was never given its text (M10-17)."""
        older = await self.query(
            "SELECT a.external_id, a.id, r.source_revision, r.content_hash FROM assets a "
            "JOIN asset_revisions r ON r.asset_id = a.id AND r.id <> a.current_revision_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched'",
            self.rig.source_id,
        )
        conn = await self.connection()
        for name, asset_id, revision, digest in older:
            for u in USERS:
                subject = user(u, self.rig.principal(u))
                found = await revision_facts.pinned(
                    conn,
                    subject,
                    scope(self.rig.source_id, principals=subject),
                    asset_id,
                    revision,
                    freshness=Freshness(30 * 86_400),
                )
                if isinstance(found, revision_facts.RevisionFacts):
                    assert (name, digest, u) in self.given, (
                        f"{u} reads by its name a text of {name} never given to him"
                    )

    async def stored_names(self) -> dict[str, tuple[Any, ...]]:
        """Revision, path, title and link of each row."""
        rows = await self.query(
            "SELECT a.external_id, r.source_revision, a.path, a.title, a.canonical_url "
            "FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s",
            self.rig.source_id,
        )
        return {row[0]: row[1:] for row in rows}

    async def withheld(self) -> set[str]:
        """Items without text whose name a write of the run changed and no answer proved: nobody
        sees those (``docs/work/M12-118.md`` decision 5)."""
        rows = await self.query(
            "SELECT a.external_id FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id "
            "JOIN permission_evidence e ON e.id = a.current_evidence_id "
            "WHERE a.source_id = %s AND r.content_hash IS NULL AND e.status = 'error'",
            self.rig.source_id,
        )
        now = await self.stored_names()
        return {str(n) for (n,) in rows if now.get(n) != self.named_before.get(n)}

    async def after_run(self, before: dict[tuple[str, str], tuple[str, str | None]]) -> None:
        now = await self.seen()
        if self.unclear:
            return
        for name, u in now:
            assert name not in self.off, f"{u} sees {name}, answered deleted or denied"
            reads = self.reads.get(name)
            if reads:
                named = reads[-1]
                assert "public" in named or self.rig.principal(u) in named, (
                    f"{u} sees {name}, which its last read did not name him for"
                )
        conflicted = {  # another text under one revision: the catalog withdraws the item
            str(row[0])
            for row in await self.query(
                "SELECT a.external_id FROM assets a JOIN permission_evidence e "
                "ON e.id = a.current_evidence_id WHERE a.source_id = %s AND e.status = 'error'",
                self.rig.source_id,
            )
        } & self.reused_names
        withheld = await self.withheld()
        for (name, u), (_, digest) in before.items():
            if name in conflicted or name in withheld:
                continue
            reads = self.reads.get(name)
            if digest is None or not reads or name not in self.never_off or name in self.off:
                continue
            if all("public" in r or self.rig.principal(u) in r for r in reads):
                assert (name, u) in now, f"{u} no longer sees {name}, though every read named him"

    async def at_rest(self) -> None:
        self.rig.connector.fail_fetch.clear()
        for name, item in self.backend.items.items():
            if not item.deleted:  # the limit is raised, and an event names each again
                self.backend.change(name, item.content)
        self.copy = False
        self.rig.connector.lagging = {}
        for kind in ("sync", "reconcile", "reconcile"):
            await self.run(kind, 0.0, 0.0)
        if self.reused:
            return  # a source whose revision stays does not say that the text changed
        now = await self.seen()
        want = {
            (name, u): (item.path, hashlib.sha256(item.content).hexdigest())
            for name, item in self.backend.items.items()
            for u in self.readers(name)
        }
        differ = sorted(key for key in now.keys() | want.keys() if now.get(key) != want.get(key))
        items = sorted({name for name, _ in differ})
        state = await self.query(
            "SELECT a.external_id, a.deleted_at IS NOT NULL, a.path, r.crawl_status, "
            "c.state, c.reason, e.status, e.principals "
            "FROM assets a LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
            "LEFT JOIN coverage_items c ON c.asset_id = a.id "
            "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id "
            "WHERE a.source_id = %s AND a.external_id = ANY(%s)",
            self.rig.source_id,
            items,
        )
        held = {
            n: (i.path, i.deleted, i.principals, n in self.backend.denied)
            for n, i in self.backend.items.items()
            if n in items
        }
        assert not differ, f"at rest: {differ}; platform {state}; source {held}"


CONNECTORS = {"without the call": Callless, "with the call": Calling, "from a copy": Calling}
FAULTS = (0.0, 0.0, 0.03, 0.06)
EACH = 10


def same_until_the_mark(content: bytes) -> str:
    """The fake's revision, over what comes before ``#``."""
    return hashlib.sha256(content.split(b"#")[0]).hexdigest()


async def run_walks(
    engine_url: str, monkeypatch: pytest.MonkeyPatch, connector: str, part: int
) -> None:
    """The walks of one part: ``EACH`` seeds, in groups of 1, 3 and 50."""
    for module in (fake_backend, fake_connector):
        monkeypatch.setattr(module, "revision_of", lambda c: "sha256-" + same_until_the_mark(c))
    for seed in range(part * EACH, (part + 1) * EACH):
        size = (1, 3, 50)[seed % 3]
        for module in (content_confirm, group_size_calc):
            monkeypatch.setattr(module, "MOST", size)
        async with make_rig(engine_url, connector_cls=CONNECTORS[connector]) as rig:
            walk = Walk(rig, seed, copy=connector == "from a copy")
            try:
                for _ in range(walk.random.randrange(4, 10)):
                    kind = walk.random.choice(["sync", "reconcile"])
                    busy = walk.random.choice([0.0, 0.2, 0.5, 0.65])
                    await walk.run(kind, busy, walk.random.choice(FAULTS))
                    for _ in range(walk.random.randrange(0, 3)):
                        walk.step()
                await walk.at_rest()
            except AssertionError as error:
                raise AssertionError(f"seed {seed}: {error}") from error
            finally:
                await walk.close()
