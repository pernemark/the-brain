"""The synthetic leak corpus (M03-4 criterion 3): every planned visibility in one table.

Built through the fake connector (M02-2) and the real sync and reconcile (M02-5), with coverage
written by the engine (M02-6), on real PostgreSQL. Each asset carries a unique canary
``LEAK-CANARY-<nnn>`` in its external id, path, title and owner (the owner is stored on its
revision); a ``skipped`` asset also carries ``REASON-CANARY-<nnn>`` in the reason ``discover``
gives. Synthetic data only: no real names, hosts or content.

For search hits (M08-2), each asset's hit payload carries ``SNIPPET-CANARY-<nnn>``, and a hit on
an older revision carries ``OLDREV-CANARY``; :data:`Corpus.revisions` holds each asset's current
revision as built, and :data:`Corpus.names` the ``source_revision`` of it (M10-11).

Subjects hold principals in the rig's own connector namespace: ``alice`` holds ``readers``, ``bob``
holds ``editors``, the service ``indexer`` holds ``admins``. Nobody else's principal is granted.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from brain.core.catalog import assets, evidence
from brain.core.connector_api import ConnectorError, FetchedItem, ItemRef, Source
from brain.core.principals import Subject, parse_principal
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.permissions.views import STATES, VisibleCounts
from brain.testing.fake_connector import FakeEvent
from tests.core.engine_support import HookedConnector, Rig, make_rig

WINDOW = 86_400
FRESHNESS = Freshness(WINDOW)
SUBJECTS = ("alice", "bob", "indexer")
HOLDS = {"alice": "readers", "bob": "editors", "indexer": "admins"}
EVERYONE = frozenset(SUBJECTS)
NOBODY: frozenset[str] = frozenset()


def canary(n: int) -> str:
    return f"LEAK-CANARY-{n:03d}"


def reason_canary(n: int) -> str:
    return f"REASON-CANARY-{n:03d}"


def snippet_canary(n: int) -> str:
    return f"SNIPPET-CANARY-{n:03d}"


OLDREV_CANARY = "OLDREV-CANARY"


@dataclass(frozen=True)
class Planned:
    """One asset of the corpus and who must see it. ``state`` None: no coverage row."""

    key: str
    n: int
    collection: str | None
    seen_by: frozenset[str]
    state: str | None
    live: bool = True

    @property
    def canary(self) -> str:
        return canary(self.n)

    @property
    def ext(self) -> str:
        return f"{self.key}-{self.canary}"

    @property
    def path(self) -> str:
        folder = self.collection or "loose"
        return f"{folder}/{self.key}-{self.canary}.txt"


# key, canary number, collection, who sees it, coverage state, live.
PLAN: tuple[Planned, ...] = (
    Planned("a1", 1, "c1", frozenset({"alice"}), "indexed"),
    Planned("a2", 2, "c1", frozenset({"bob"}), "indexed"),
    Planned("a3", 3, "c1", EVERYONE, "indexed"),  # public
    Planned("a4", 4, "c2", frozenset({"alice", "bob"}), "indexed"),
    Planned("a5", 5, "c3", frozenset({"indexer"}), "indexed"),  # c3: only admins items
    Planned("a6", 6, None, frozenset({"alice"}), "indexed"),
    Planned("u1", 7, "c1", NOBODY, "indexed"),  # evidence unknown
    Planned("e1", 8, "c2", NOBODY, "indexed"),  # evidence error (the read failed)
    Planned("p1", 9, "c1", NOBODY, "indexed"),  # platform principals: refused, error evidence
    Planned("d1", 10, "c1", NOBODY, None, live=False),  # deleted after its first read
    Planned("t1", 11, None, NOBODY, None, live=False),  # tombstone: never seen live
    Planned("s1", 12, "c2", frozenset({"alice"}), "skipped"),
    Planned("s2", 13, "c3", frozenset({"indexer"}), "skipped"),
    Planned("f1", 14, "c1", frozenset({"alice"}), "failed"),
    Planned("z1", 15, "c2", NOBODY, "denied"),
    Planned("r1", 16, "c2", frozenset({"indexer"}), "indexed"),  # readers, then revoked to admins
    Planned("st1", 17, "c1", NOBODY, "indexed"),  # evidence stale by one second
    Planned("x1", 18, None, frozenset({"alice"}), None),  # visible, no coverage row
    Planned("x2", 19, "c1", NOBODY, None),  # no evidence at all
)
# Canaries that belong to no asset row's current values: the stale ``changed`` path of d1, and
# the asset of another source, outside every scope.
STALE_PATH_CANARY = canary(20)
OTHER_SOURCE_CANARY = canary(21)
# The snippet of a hit for an id that never existed.
NEVER_SNIPPET_N = 22
COLLECTIONS = ("c1", "c2", "c3", "c4")  # c4 is declared and stays empty


class CanaryConnector(HookedConnector):
    """The rig's connector, with a title and an owner that carry the item's canary."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.marks: dict[str, str] = {}

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        mark = self.marks.get(item_ref.external_id)
        if mark is None:
            return item
        return dataclasses.replace(item, title=f"title {mark}", owner=f"owner-{mark}")


@dataclass
class Corpus:
    rig: Rig
    other: Rig
    ids: dict[str, UUID] = field(default_factory=dict)
    collections: dict[str, UUID] = field(default_factory=dict)
    other_asset: UUID | None = None
    revisions: dict[str, UUID | None] = field(default_factory=dict)  # key: current revision
    names: dict[str, str] = field(default_factory=dict)  # key: its ``source_revision``

    @property
    def source(self) -> UUID:
        return self.rig.source_id

    def subject(self, name: str) -> Subject:
        held = [parse_principal(self.rig.principal(HOLDS[name]))]
        if name == "indexer":
            return Subject("service", name, held)
        return Subject("user", name, held)

    def scope(self, name: str, *sources: UUID) -> EffectiveScope:
        """The pair ``run_identity.resolve`` builds: the subject's own principals, and by default
        the main source only (the other source is out of scope)."""
        chosen = sources or (self.rig.source_id,)
        return EffectiveScope(frozenset(chosen), self.subject(name).principals, narrowed=False)

    def visible(self, name: str) -> list[Planned]:
        return [p for p in PLAN if name in p.seen_by]

    def verified(self, name: str) -> list[Planned]:
        """The assets a search hit at its current revision shows ``name``: visible, and the
        current revision ``fetched`` (coverage ``indexed``; not s1, s2, f1 or x1)."""
        return [p for p in self.visible(name) if p.state == "indexed"]

    def invisible_canaries(self, name: str) -> list[str]:
        hidden = [p.canary for p in PLAN if name not in p.seen_by]
        hidden += [STALE_PATH_CANARY, OTHER_SOURCE_CANARY]
        hidden += [reason_canary(p.n) for p in PLAN if p.state == "skipped"]  # nobody sees reasons
        shown = {p.n for p in self.verified(name)}
        hidden += [snippet_canary(p.n) for p in PLAN if p.n not in shown]
        hidden += [snippet_canary(21), snippet_canary(NEVER_SNIPPET_N), OLDREV_CANARY]
        return hidden

    def expected_counts(self, name: str) -> list[VisibleCounts]:
        tallies: dict[UUID | None, list[int]] = {}
        for planned in self.visible(name):
            key = None if planned.collection is None else self.collections[planned.collection]
            tally = tallies.setdefault(key, [0] * (len(STATES) + 1))
            if planned.state is not None:
                tally[STATES.index(planned.state)] += 1
            tally[-1] += 1
        order = sorted(tallies, key=lambda k: (k is not None, k or UUID(int=0)))
        return [VisibleCounts(k, *tallies[k]) for k in order]

    def expected_paths(self, name: str) -> list[str]:
        return sorted(p.path for p in self.visible(name))


def _add(rig: Rig, connector: CanaryConnector, planned: Planned, *groups: str) -> None:
    rig.backend.add(
        planned.ext,
        planned.path,
        f"content of {planned.key}".encode(),
        principals=list(groups),
        collection=planned.collection,
    )
    connector.marks[planned.ext] = planned.canary


async def _catalog_asset(rig: Rig, planned: Planned, principals: list[str] | None) -> UUID:
    """An asset written through the catalog modules, not the engine: no coverage row; evidence
    through ``evidence.record`` when ``principals`` is given."""
    async with rig.pool.connection() as conn:
        await conn.set_autocommit(True)
        applied = await assets.apply_change(
            conn,
            assets.Change(
                source_id=rig.source_id,
                external_id=planned.ext,
                kind="added",
                change_key=f"catalog-{planned.key}",
                path=planned.path,
                title=f"title {planned.canary}",
            ),
        )
        assert applied.asset_id is not None
        if principals is not None:
            when = datetime.now(UTC) - timedelta(seconds=1)
            await evidence.record(conn, applied.asset_id, "known", principals, when)
        return applied.asset_id


async def _populate(rig: Rig, other: Rig) -> Corpus:
    connector = rig.connector
    assert isinstance(connector, CanaryConnector)
    corpus = Corpus(rig, other)
    plan = {p.key: p for p in PLAN}
    readers, editors, admins = (rig.principal(g) for g in ("readers", "editors", "admins"))
    for name in COLLECTIONS:
        rig.backend.collection(name, f"Collection {name}")
    _add(rig, connector, plan["a1"], readers)
    _add(rig, connector, plan["a2"], editors)
    _add(rig, connector, plan["a3"], "public")
    _add(rig, connector, plan["a4"], readers, editors)
    _add(rig, connector, plan["a5"], admins)
    _add(rig, connector, plan["a6"], readers)
    _add(rig, connector, plan["u1"], readers)
    rig.backend.unknown.add(plan["u1"].ext)
    _add(rig, connector, plan["e1"], readers)
    connector.fail_permissions[plan["e1"].ext] = ConnectorError("permissions read failed")
    # Platform principals: the connector reports them and the contract refuses the evidence, so
    # the engine records ``error`` evidence (amendment M02-10 1).
    _add(rig, connector, plan["p1"], "user:id/alice", "service:name/indexer")
    _add(rig, connector, plan["d1"], readers)
    _add(rig, connector, plan["f1"], readers)
    rig.backend.failing.add(plan["f1"].ext)
    _add(rig, connector, plan["z1"], readers)
    rig.backend.denied.add(plan["z1"].ext)
    _add(rig, connector, plan["r1"], readers)
    _add(rig, connector, plan["st1"], readers)
    stale = datetime.now(UTC) - timedelta(seconds=WINDOW + 1)
    connector.read_at[plan["st1"].ext] = stale
    await rig.sync()

    # d1 deleted after its first read; then a stale ``changed`` for it with a new canary path.
    rig.backend.delete(plan["d1"].ext)
    await rig.sync()
    events = rig.backend.events
    stale_path = f"c1/d1-{STALE_PATH_CANARY}.txt"
    events.append(FakeEvent(len(events) + 1, "changed", plan["d1"].ext, stale_path, "r-x", "c1"))
    # t1: a deletion of an item the platform never saw, which leaves a tombstone.
    t1 = plan["t1"]
    events.append(FakeEvent(len(events) + 1, "deleted", t1.ext, t1.path, None, None))
    await rig.sync()

    # r1 revoked: the source changes its permissions silently; reconcile reads them again.
    rig.backend.set_permissions(plan["r1"].ext, [admins])
    # s1 and s2 are first seen by reconcile, whose ``discover`` lists them ``skipped`` with a
    # reason that carries a canary. (Their ``added`` events stay unread: a later sync in a test
    # would fetch them.)
    _add(rig, connector, plan["s1"], readers)
    rig.backend.skipped[plan["s1"].ext] = f"not indexed {reason_canary(plan['s1'].n)}"
    _add(rig, connector, plan["s2"], admins)
    rig.backend.skipped[plan["s2"].ext] = f"not indexed {reason_canary(plan['s2'].n)}"
    await rig.reconcile()

    corpus.ids[plan["x1"].key] = await _catalog_asset(rig, plan["x1"], [readers])
    corpus.ids[plan["x2"].key] = await _catalog_asset(rig, plan["x2"], None)
    for row in await rig.rows(
        "SELECT external_id, id FROM assets WHERE source_id = %s", rig.source_id
    ):
        corpus.ids[row[0].split("-", 1)[0]] = row[1]
    for row in await rig.rows(
        "SELECT external_id, current_revision_id FROM assets WHERE source_id = %s", rig.source_id
    ):
        corpus.revisions[row[0].split("-", 1)[0]] = row[1]
    for row in await rig.rows(
        "SELECT a.external_id, r.source_revision FROM assets a "
        "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.source_id = %s",
        rig.source_id,
    ):
        corpus.names[row[0].split("-", 1)[0]] = row[1]
    for row in await rig.rows(
        "SELECT external_id, id FROM collections WHERE source_id = %s", rig.source_id
    ):
        corpus.collections[row[0]] = row[1]

    # Another source, outside the scopes the tests pass unless they say so: one public asset.
    other.backend.add(
        f"o1-{OTHER_SOURCE_CANARY}",
        f"docs/o1-{OTHER_SOURCE_CANARY}.txt",
        b"other",
        principals=["public"],
    )
    await other.sync()
    found = await other.asset(f"o1-{OTHER_SOURCE_CANARY}")
    corpus.other_asset, corpus.revisions["other"] = found[0], found[3]
    return corpus


@asynccontextmanager
async def build(url: str) -> AsyncIterator[Corpus]:
    async with (
        make_rig(url, connector_cls=CanaryConnector) as rig,
        make_rig(url, connector_cls=CanaryConnector) as other,
    ):
        yield await _populate(rig, other)
