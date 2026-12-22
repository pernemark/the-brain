"""The retired corpus of M12-12: two sources, a collection to retire, relationships around it.

SYNTHETIC FIXTURES. Every source, collection, item, path, title, key and principal here is made up
for these tests (``retire-src``, ``other-src``, ``docs/...`` paths, ``url:https://example.test/...``
keys). No real name, host or document.

Built through the fake connector and the real sync (as the M03-4 corpus), on a database of its own
so the source names are exactly ``retire-src`` and ``other-src``. Relationships come from
``brain.relationships.store.record``. Each item carries its canary (``RETIRED-CANARY-<n>`` for an
item of retire-src's ``A``, ``LIVE-CANARY-<n>`` for a live one, ``DELETED-CANARY-<n>`` for the
item deleted at the source) in its external id, path, title and search-hit payload.

``alice`` holds ``readers`` and the service ``indexer`` holds ``admins`` of both sources; both see
every item granted to ``readers`` and ``admins`` or to ``public`` while it is live. The scope of
each is both sources (the indexer's stored sources include both).
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import sources
from brain.core.principals import Subject, parse_principal
from brain.extraction.anchors import LineAnchor
from brain.permissions import collection_states
from brain.permissions.hit_verification import Hit
from brain.permissions.scope_policy import EffectiveScope
from brain.relationships import store
from brain.relationships.claims import Claim, RevisionRef
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.engine_support import Rig, make_rig
from tests.permissions.leak.corpus import FRESHNESS, CanaryConnector

__all__ = ["FRESHNESS", "ITEMS", "Corpus", "Item", "build", "fresh_corpus"]

AConn = psycopg.AsyncConnection[Any]
RETIRE_SRC = "retire-src"
OTHER_SRC = "other-src"
PRIVATE = ("readers", "admins")
PUBLIC = ("public",)
SUBJECTS = ("alice", "indexer")
HOLDS = {"alice": "readers", "indexer": "admins"}
LINK = frozenset({"link"})


@dataclass(frozen=True)
class Item:
    """One item: its key, number, source (``retire`` or ``other``), collection and grant."""

    key: str
    n: int
    source: str
    collection: str | None
    groups: tuple[str, ...]
    deleted: bool = False

    @property
    def retired(self) -> bool:
        """In retire-src's ``A``: the items the tests retire."""
        return self.source == "retire" and self.collection == "A"

    @property
    def canary(self) -> str:
        if self.deleted:
            return f"DELETED-CANARY-{self.n:03d}"
        return f"{'RETIRED' if self.retired else 'LIVE'}-CANARY-{self.n:03d}"

    @property
    def ext(self) -> str:
        return f"{self.key}-{self.canary}"

    @property
    def path(self) -> str:
        return f"docs/{self.collection or 'loose'}/{self.key}-{self.canary}.txt"

    @property
    def payload(self) -> str:
        return f"snippet {self.canary}"


ITEMS: tuple[Item, ...] = (
    Item("ar", 1, "retire", "A", PRIVATE),
    Item("ap", 2, "retire", "A", PUBLIC),
    Item("br", 3, "retire", "B", PRIVATE),
    Item("bp", 4, "retire", "B", PUBLIC),
    Item("nr", 5, "retire", None, PRIVATE),
    Item("or", 6, "other", "A", PRIVATE),
    Item("op", 7, "other", "A", PUBLIC),
    Item("dd", 8, "retire", "D", PRIVATE, deleted=True),  # deleted at the source
)
BY_KEY = {item.key: item for item in ITEMS}
RETIRED = tuple(item for item in ITEMS if item.retired)
LIVE = tuple(item for item in ITEMS if not item.retired and not item.deleted)
RETIRED_CANARIES = tuple(item.canary for item in RETIRED)


def url(name: str) -> str:
    return f"url:https://example.test/{name}"


# The relationships: (name, evidence item, subject item, object item). Hidden rows carry the
# evidence item's canary in their qualifier when that item is retired.
EDGES = (
    ("a-to-b", "ar", "ar", "br"),  # an A item as subject
    ("b-to-a", "br", "br", "ar"),  # a B item as subject, an A item as object
    ("b-to-b-by-a", "ar", "br", "bp"),  # a B-to-B edge whose only evidence asset is an A item
    ("b-to-b", "br", "br", "bp"),  # a B-to-B edge with B evidence
)


@dataclass
class Corpus:
    rig: Rig
    other: Rig
    ids: dict[str, UUID] = field(default_factory=dict)
    revisions: dict[str, UUID] = field(default_factory=dict)
    collections: dict[str, UUID] = field(default_factory=dict)  # "A", "B", "D", "other:A"

    @property
    def url(self) -> str:
        return self.rig.url

    @property
    def sources(self) -> tuple[UUID, UUID]:
        return (self.rig.source_id, self.other.source_id)

    def subject(self, name: str) -> Subject:
        held = [parse_principal(r.principal(HOLDS[name])) for r in (self.rig, self.other)]
        return Subject("service" if name == "indexer" else "user", name, held)

    def everyone(self) -> Subject:
        """A user holding every group of both sources."""
        groups = ("readers", "admins", "editors")
        held = [parse_principal(r.principal(g)) for r in (self.rig, self.other) for g in groups]
        return Subject("user", "everyone", held)

    def scope(self, subject: Subject) -> EffectiveScope:
        return EffectiveScope(frozenset(self.sources), subject.principals, narrowed=False)

    def hits(self) -> list[Hit[str]]:
        return [Hit(self.ids[i.key], self.revisions[i.key], i.payload) for i in ITEMS]

    def hit(self, key: str) -> Hit[str]:
        return Hit(self.ids[key], self.revisions[key], BY_KEY[key].payload)

    async def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        return await self.rig.rows(query, *params)

    async def deleted_at(self, key: str) -> datetime | None:
        found = await self.rows("SELECT deleted_at FROM assets WHERE id = %s", self.ids[key])
        value: datetime | None = found[0][0]
        return value

    async def assert_retired_not_deleted(self) -> None:
        """Every item of ``A`` keeps ``deleted_at`` NULL: the retired state alone hides it."""
        for item in RETIRED:
            assert await self.deleted_at(item.key) is None

    async def retire(self, name: str = "A") -> datetime:
        """Retire a collection in a committed transaction of its own."""
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            stored = await collection_states.retire(conn, self.collections[name])
        assert stored is not None
        return stored

    async def reinstate(self, name: str = "A") -> bool | None:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            return await collection_states.reinstate(conn, self.collections[name])


def serialise(value: Any) -> str:
    """Every field of ``value`` as JSON (sets and dicts as sorted lists), then its ``repr``."""

    def plain(item: Any) -> Any:
        if dataclasses.is_dataclass(item) and not isinstance(item, type):
            return dataclasses.asdict(item)
        if isinstance(item, dict):
            return sorted(([str(k), plain(v)] for k, v in item.items()), key=str)
        if isinstance(item, set | frozenset | list | tuple):
            found = [plain(member) for member in item]
            return sorted(found, key=str) if isinstance(item, set | frozenset) else found
        return item

    if isinstance(value, set | frozenset):
        shown = repr(sorted(value, key=str))
    elif isinstance(value, dict):  # the order of a dict built from rows is not part of it
        shown = repr(sorted(value.items(), key=str))
    else:
        shown = repr(value)
    return json.dumps(plain(value), default=str, sort_keys=True) + "|" + shown


def leaked(text: str, canaries: Iterable[str] = RETIRED_CANARIES) -> list[str]:
    return [mark for mark in canaries if mark in text]


async def named_rig(base: Rig, name: str) -> Rig:
    """The rig, pointed at a source named ``name`` of the same connector type."""
    async with await psycopg.AsyncConnection.connect(base.url, autocommit=True) as conn:
        created = await sources.upsert(
            conn, name=name, connector_type=base.connector_type, schedule="*/5 * * * *"
        )
    return dataclasses.replace(base, source_id=created.id)


def _add(rig: Rig, item: Item) -> None:
    rig.backend.add(
        item.ext,
        item.path,
        f"content of {item.key}".encode(),
        principals=[g if g == "public" else rig.principal(g) for g in item.groups],
        collection=item.collection,
    )
    connector = rig.connector
    assert isinstance(connector, CanaryConnector)
    connector.marks[item.ext] = item.canary


def add_item(rig: Rig, item: Item) -> None:
    """Make ``item`` exist at the source (it is read by the next sync)."""
    _add(rig, item)


async def _relationships(corpus: Corpus) -> None:
    async with await psycopg.AsyncConnection.connect(corpus.url, autocommit=True) as conn:
        planned: dict[str, list[Claim]] = {}
        for n, (name, on, subject, obj) in enumerate(EDGES, start=1):
            evidence = BY_KEY[on]
            qualifier = f"by {evidence.canary}" if evidence.retired else None
            claim = Claim(
                corpus.ids[subject],
                "links_to",
                url(name),
                corpus.ids[obj],
                LineAnchor(n, n),
                "link",
                qualifier,
            )
            planned.setdefault(on, []).append(claim)
        for on, claims in planned.items():
            ref = RevisionRef(corpus.ids[on], corpus.revisions[on])
            recorded = await store.record(conn, ref, LINK, claims)
            assert recorded.status == "written"


async def _populate(rig: Rig, other: Rig) -> Corpus:
    corpus = Corpus(rig, other)
    for name in ("A", "B", "D"):
        rig.backend.collection(name, f"Collection {name}")
    other.backend.collection("A", "Collection A")
    for item in ITEMS:
        _add(rig if item.source == "retire" else other, item)
    await rig.sync()
    await other.sync()
    for item in ITEMS:
        found = await (rig if item.source == "retire" else other).asset(item.ext)
        corpus.ids[item.key], corpus.revisions[item.key] = found[0], found[3]
    await _relationships(corpus)
    for item in ITEMS:
        if item.deleted:
            rig.backend.delete(item.ext)
    await rig.sync()
    for prefix, made in (("", rig), ("other:", other)):
        for external_id, collection_id in await made.rows(
            "SELECT external_id, id FROM collections WHERE source_id = %s", made.source_id
        ):
            corpus.collections[prefix + external_id] = collection_id
    return corpus


@asynccontextmanager
async def build(url: str) -> AsyncIterator[Corpus]:
    async with (
        make_rig(url, connector_cls=CanaryConnector) as base,
        make_rig(url, connector_cls=CanaryConnector) as other_base,
    ):
        rig = await named_rig(base, RETIRE_SRC)
        other = await named_rig(other_base, OTHER_SRC)
        yield await _populate(rig, other)


@asynccontextmanager
async def fresh_corpus() -> AsyncIterator[Corpus]:
    """The corpus on a migrated database of its own (source names are unique per database)."""
    with temporary_database(services.database_url()) as url:
        async with build(url) as made:
            yield made
