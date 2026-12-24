"""The corpus of the search leak suite (M08-7): what ``s`` may see, and beside it one hidden item
for each condition that hides one. SYNTHETIC DATA ONLY: made-up titles, paths, links and
principals.

Every condition is switched on in the catalog after indexing and without another job, so that both
engines still hold the item. Old evidence is made old in the catalog, never by moving a clock:
``revision_facts.current`` takes none. The rows are written in SQL, because the engine refuses
some of them (evidence older than the current one, a platform principal).

M10-6 may import this package read-only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from brain.core.principals import Subject
from brain.permissions.index_terms_policy import FIELD_TERMS, FIELD_VERSION
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_bulk import Shard, change, spool_archive
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, canary
from tests.search.support import ALICE, lines

EMBEDDER = FakeEmbedder(8)
DAVE = "github:user/dave"
# The searching subject ``s``, and the one the "never granted" item is granted to.
S = q.person(ALICE)
D = q.person(DAVE)

Placement = Literal["page", "both", "code"]
PLACEMENTS: tuple[Placement, ...] = ("page", "both", "code")


# ---- changes to the catalog --------------------------------------------------------------------


async def evidence(
    both: Both,
    assets: Collection[UUID],
    *principals: str,
    status: str = "known",
    age: timedelta = timedelta(),
) -> None:
    """Make new evidence, read ``age`` ago, the current one of ``assets``."""
    await both.world.execute(
        "WITH e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "SELECT unnest(%s::uuid[]), %s, %s::text[], now() - %s RETURNING id, asset_id) "
        "UPDATE assets SET current_evidence_id = e.id FROM e WHERE assets.id = e.asset_id",
        list(assets),
        status,
        list(principals),
        age,
    )


async def current_revision(both: Both, asset: UUID, crawl_status: str) -> None:
    """A new current revision that could not be read."""
    await both.world.execute(
        "WITH r AS (INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, reason) "
        "VALUES (%s, %s, %s, 'denied') RETURNING id, asset_id) "
        "UPDATE assets SET current_revision_id = r.id FROM r WHERE assets.id = r.asset_id",
        asset,
        uuid4().hex,
        crawl_status,
    )


async def note(both: Both, source: UUID, *, partial: bool = False) -> None:
    """The note of the source's latest finished pass."""
    await both.world.execute(
        "INSERT INTO coverage_sources (source_id, partial, finished_at) VALUES (%s, %s, now()) "
        "ON CONFLICT (source_id) DO UPDATE SET partial = excluded.partial",
        source,
        partial,
    )


async def describe(both: Both, asset: UUID, title: str, link: str) -> None:
    """The title and links of an asset, which the bulk helpers leave empty."""
    await both.world.execute(
        "UPDATE assets SET title = %s, canonical_url = %s WHERE id = %s", title, link, asset
    )
    await both.world.execute(
        "UPDATE asset_revisions SET canonical_url = %s WHERE asset_id = %s", link, asset
    )


async def collect(both: Both, source: UUID, assets: Collection[UUID]) -> UUID:
    """Put ``assets`` in a new collection of ``source``."""
    rows = await both.world.rows(
        "INSERT INTO collections (source_id, external_id, name) VALUES (%s, %s, 'synthetic') "
        "RETURNING id",
        source,
        uuid4().hex,
    )
    made = UUID(str(rows[0][0]))
    await both.world.execute(
        "UPDATE assets SET collection_id = %s WHERE id = ANY(%s)", made, list(assets)
    )
    return made


# ---- the conditions ----------------------------------------------------------------------------


@dataclass
class Item:
    """A hidden item, or one that only an index holds: its canaries, and its repository."""

    condition: str
    source: UUID
    asset: UUID
    marks: dict[str, str]
    shard: Shard | None = None

    @property
    def shown(self) -> list[str]:
        """The canaries that an answer shows to those who may see the item."""
        return [mark for role, mark in self.marks.items() if role != "principal"]


@dataclass(frozen=True)
class Condition:
    """How an item is hidden, and what the engines still say of it afterwards. OpenSearch either
    names it in a search answer, or its filter refuses it. Zoekt serves its repository: it is
    kept out of every request, its list included (M08-24), or it is asked and offers it; "unlisted"
    is kept out as well, because its source is not searched."""

    hide: Callable[[Both, Item], Awaitable[None]]
    opensearch: Literal["offered", "filtered"] = "offered"
    zoekt: Literal["kept out", "offered", "unlisted"] = "kept out"
    # Where the item is, and who sees it before it is hidden.
    source: Literal["main", "disabled", "outside"] = "main"
    control: Literal["s", "dave", "wide"] = "s"


async def _nothing(both: Both, item: Item) -> None:
    """Hidden from the start."""


async def _delete(both: Both, item: Item) -> None:
    await both.world.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", item.asset)


async def _retire(both: Both, item: Item) -> None:
    await both.world.execute(
        "UPDATE collections SET retired_at = now() "
        "WHERE id = (SELECT collection_id FROM assets WHERE id = %s)",
        item.asset,
    )


async def _disable(both: Both, item: Item) -> None:
    await both.world.execute("UPDATE sources SET enabled = false WHERE id = %s", item.source)


async def _missing(both: Both, item: Item) -> None:
    await both.world.execute(
        "UPDATE assets SET current_evidence_id = NULL WHERE id = %s", item.asset
    )


def _reader(item: Item) -> str:
    """Somebody else who may see the item, before and after a revocation."""
    return f"github:user/{item.marks['principal']}"


STALE = timedelta(seconds=q.DAY.default_seconds + 1)
CONDITIONS: dict[str, Condition] = {
    "never granted": Condition(_nothing, opensearch="filtered", control="dave"),
    "revoked": Condition(lambda b, i: evidence(b, [i.asset], _reader(i))),
    "unknown": Condition(lambda b, i: evidence(b, [i.asset], status="unknown")),
    "error": Condition(lambda b, i: evidence(b, [i.asset], status="error")),
    "no evidence": Condition(_missing),
    "stale": Condition(lambda b, i: evidence(b, [i.asset], ALICE, "public", age=STALE)),
    "deleted": Condition(_delete),
    "retired": Condition(_retire),
    "disabled": Condition(_disable, source="disabled"),
    "outside": Condition(
        _nothing, opensearch="filtered", zoekt="unlisted", source="outside", control="wide"
    ),
    "failed": Condition(lambda b, i: current_revision(b, i.asset, "failed")),
    "skipped": Condition(lambda b, i: current_revision(b, i.asset, "skipped")),
    "newer revision": Condition(
        lambda b, i: change(b.code, [i.asset], b"rewritten\n"), zoekt="offered"
    ),
    "platform principal": Condition(
        lambda b, i: evidence(b, [i.asset], f"user:id/{i.marks['principal']}")
    ),
}
# Of the index alone: the document of an id that never existed is offered, the others filtered.
GHOSTS = {"ghost": "offered", "no terms": "filtered", "other version": "filtered"}


# ---- the world ---------------------------------------------------------------------------------

FILLER = "one two three four five six seven eight nine ten"
# Best first, and in one direction for title, path and body: the order of texts that match about
# as well may depend on documents nobody sees (M08-7 decision 3).
VISIBLE: tuple[tuple[str, str, str], ...] = (
    (WORD, WORD, f"{WORD} {WORD} {WORD}"),
    (f"the {WORD} notes", f"{WORD}-notes/b.txt", f"a {WORD} {FILLER}"),
    ("third", "third.txt", " ".join([f"one {WORD}", *[FILLER] * 6])),
)


@dataclass
class LeakWorld:
    """One placement of the matrix. ``sources`` are the ones every search names."""

    both: Both
    placement: Placement
    main: UUID
    disabled: UUID
    outside: UUID
    visible: list[UUID] = field(default_factory=list)
    hidden: list[Item] = field(default_factory=list)
    ghosts: list[Item] = field(default_factory=list)
    shards: list[Shard] = field(default_factory=list)

    @property
    def sources(self) -> tuple[UUID, UUID]:
        return self.main, self.disabled

    async def add(
        self, source: UUID, repo: int, title: str, path: str, body: str, link: str
    ) -> tuple[UUID, Shard | None]:
        """One item, granted to alice, in a repository of its own unless ``repo`` is 0."""
        both = self.both
        if self.placement == "page":
            asset = await both.world.add(source, path, lines(body), title=title, path=path)
            await describe(both, asset, title, link)
            return asset, None
        made = await both.files(
            source, repo, {path: body.encode() + b"\n"}, documents=self.placement == "both"
        )
        self.shards.append(made)
        await describe(both, made.assets[path], title, link)
        return made.assets[path], made

    async def index(self) -> None:
        """Run the index job for every source and wait until both engines serve what was made."""
        if self.placement != "code":
            await self.both.index(self.main, self.disabled, self.outside, embedder=EMBEDDER)
        await self.both.serve(*self.shards)

    async def add_hidden(self) -> None:
        """One item for each condition, visible for now, and what only an index holds."""
        for repo, (name, condition) in enumerate(CONDITIONS.items(), start=201):
            source = getattr(self, condition.source)
            marks = {role: canary(role) for role in ("title", "path", "body", "link")}
            marks["principal"] = canary("principal")
            asset, made = await self.add(
                source,
                repo,
                f"{WORD} {marks['title']}",
                f"{marks['path']}/{WORD}",
                f"{WORD} {WORD} {WORD} {marks['body']}",
                f"https://example.test/{marks['link']}",
            )
            readers = {"s": ALICE, "dave": DAVE, "wide": "public"}[condition.control]
            if name == "retired":
                await collect(self.both, source, [asset])
            item = Item(name, source, asset, marks, made)
            await evidence(self.both, [asset], readers, _reader(item))
            self.hidden.append(item)
        if self.placement != "page":
            await self._bare_shard()
        await self.index()
        if self.placement != "code":
            await self._ghost_documents()

    async def _bare_shard(self) -> None:
        """A shard Zoekt serves and no manifest describes."""
        marks = {role: canary(role) for role in ("path", "body")}
        path, snapshot = f"{marks['path']}/{WORD}", uuid4().hex * 2
        made = Shard(self.main, 299, snapshot, {})
        await spool_archive(
            self.both.code, made.name, snapshot, {path: f"{WORD} {marks['body']}\n".encode()}
        )
        self.shards.append(made)
        self.ghosts.append(Item("no manifest", self.main, uuid4(), marks, made))

    async def _ghost_documents(self) -> None:
        """Documents of ids that never existed, each a copy of the best visible one with other
        text: one as it is, one without terms, one with terms of another version."""
        world = self.both.world
        best = (await world.documents())[f"{self.visible[0]}:0"]
        written: dict[str, dict[str, Any]] = {}
        for name in GHOSTS:
            asset = uuid4()
            marks = {role: canary(role) for role in ("title", "path", "body")}
            document = {
                **best,
                "asset_id": str(asset),
                "revision_id": str(uuid4()),
                "title": f"{WORD} {marks['title']}",
                "path": f"{marks['path']}/{WORD}",
                "body": f"{WORD} {marks['body']}",
            }
            if name == "no terms":
                del document[FIELD_TERMS]
            if name == "other version":
                document[FIELD_VERSION] = document[FIELD_VERSION] + 1
            written[f"{asset}:0"] = document
            self.ghosts.append(Item(name, self.main, asset, marks))
        await q.put(world, await world.index(), written)
        assert set(written) <= set(await world.documents())

    async def hide(self) -> None:
        """Switch every condition on, in the catalog alone."""
        for item in self.hidden:
            await CONDITIONS[item.condition].hide(self.both, item)

    async def hidden_ids(self) -> dict[UUID, str]:
        """Every id of the hidden part, with the condition it belongs to: the items, their
        revisions, evidence and collections, and the two sources that hold nothing visible."""
        found = {item.asset: item.condition for item in [*self.hidden, *self.ghosts]}
        rows = await self.both.world.rows(
            "SELECT id, asset_id FROM asset_revisions WHERE asset_id = ANY(%s) "
            "UNION ALL SELECT id, asset_id FROM permission_evidence WHERE asset_id = ANY(%s) "
            "UNION ALL SELECT collection_id, id FROM assets "
            "WHERE id = ANY(%s) AND collection_id IS NOT NULL",
            *[list(found)] * 3,
        )
        found |= {UUID(str(row[0])): found[UUID(str(row[1]))] for row in rows}
        return found | {self.disabled: "disabled", self.outside: "outside"}

    def marks(self) -> dict[str, str]:
        """Every canary of the hidden part, with its condition."""
        return {
            mark: item.condition
            for item in [*self.hidden, *self.ghosts]
            for mark in item.marks.values()
        }


async def build(both: Both, placement: Placement) -> LeakWorld:
    """The visible part alone. Every source exists, with the note of a complete pass."""
    make = both.world.source if placement == "page" else both.code.source
    found = LeakWorld(both, placement, await make(), await make(), await make())
    for source in (found.main, found.disabled, found.outside):
        await note(both, source)
    for repo, (title, path, body) in enumerate(VISIBLE, start=101):
        link = f"https://example.test/visible/{repo}"
        asset, _ = await found.add(found.main, repo, title, path, body, link)
        found.visible.append(asset)
    await found.index()
    return found


# ---- helpers of the smaller cases ----------------------------------------------------------------


async def page(
    both: Both,
    source: UUID,
    path: str,
    body: str,
    *principals: str,
    title: str | None = None,
) -> UUID:
    """A page of the document index, granted to alice unless told otherwise."""
    return await both.world.add(
        source, path, lines(body), title=title, path=path, principals=principals or (ALICE,)
    )


async def file(
    both: Both, source: UUID, repo: int, path: str, body: str, *principals: str
) -> tuple[UUID, Shard]:
    """A file in both indexes, in a repository of its own."""
    made = await both.files(source, repo, {path: body.encode() + b"\n"}, documents=True)
    if principals:
        await evidence(both, [made.assets[path]], *principals)
    return made.assets[path], made


def in_zoekt(shards: Iterable[Shard]) -> dict[str, str]:
    """The snapshot of each repository, by the name Zoekt has for it."""
    return {c.repository_name(made.source, made.repo): made.snapshot for made in shards}


def nobody() -> Subject:
    """A subject without principals of any source system."""
    return q.person()
