"""The world of the leak suite of the read API (M10-6 decision 1): one catalog on real PostgreSQL,
OpenSearch, Zoekt and S3, asked through every operation. SYNTHETIC DATA ONLY: made-up titles,
paths, links, sheet names, principals and source names.

The visible part is three files. The hidden part is, for each condition of
``tests.search.leak.world``, a file in both indexes and a workbook in the document index, each
with an older revision and one that was not fetched, and the relationships of :meth:`record_links`
between them and the visible files. Its ids are known before it is made (:meth:`planned`), so an
operation can be asked for an item that does not exist yet.

M10-8 asks the same world through the MCP server: an :class:`App` makes its ``Surface`` with
``over``, and a test that starts another process does so with ``App.serve``.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

import httpx

from brain.api.app import create_app
from brain.api.search_engines import SearchEngines
from brain.config import Settings
from brain.core.content_store import ContentStore
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import SheetAnchor
from brain.extraction.document import Document, Element
from brain.extraction.parts_job import make_parts
from brain.relationships import store as relationships
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.item_support import Recorder
from tests.api.leak.marks import Mark
from tests.api.leak.surface import HttpSurface, Run, Surface
from tests.api.read_support import WIDE_LIMITS, CountingFactory, Reads
from tests.api.run_support import CountingAuthenticator, connections_to, new_service
from tests.relationships.leak.graph_corpus import LINK, link, url
from tests.relationships.support import Doc
from tests.search import query_support as q
from tests.search.code_bulk import Shard
from tests.search.combined_support import Both
from tests.search.leak import world as lower
from tests.search.leak.canaries import canary
from tests.search.leak.world import CONDITIONS, DAVE, EMBEDDER, Item, LeakWorld
from tests.search.support import ALICE, BOB

NEVER: Final = UUID("00000000-0000-4000-8000-00000000dead")
"""An id that no item and no source has."""
PLAIN: Final = "text/plain; charset=utf-8"
WORKBOOK: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SERVICE: Final = "indexer"
# With a newer revision the item is still there to see: only the search must not show the old text.
STILL_THERE: Final = frozenset({"newer revision"})
# The current revision could not be read, and the caller may see the item: a pinned read says that
# the revision is unavailable, and nothing else (M10-11).
UNREADABLE: Final = frozenset({"failed", "skipped"})


# ---- the application -----------------------------------------------------------------------------


class Serve(Protocol):
    """:func:`serving`, or what serves the same world over another transport."""

    def __call__(self, both: Both, **settings: Any) -> AbstractAsyncContextManager[App]: ...


@dataclass
class App:
    """``create_app`` over the world, counting what each request costs."""

    reads: Reads
    factory: CountingFactory
    store: Recorder
    opensearch: q.Tapped
    zoekt: q.Tapped
    serve: Serve
    over: Callable[[Reads], Surface] = HttpSurface

    @property
    def surface(self) -> Surface:
        return self.over(self.reads)

    def spent(self) -> tuple[int, int, int]:
        """The connections borrowed, and the requests to the store and to the engines, so far."""
        engines = len(self.opensearch.exchanges) + len(self.zoekt.exchanges)
        return self.factory.borrowed, len(self.store.gets), engines


def people(**changed: list[str]) -> FakeMappingProvider:
    """The groups of each user; ``changed`` replaces some."""
    held = {"alice": [ALICE], "bob": [BOB], "dave": [DAVE], **changed}
    return FakeMappingProvider(direct=held)


@asynccontextmanager
async def serving(
    both: Both,
    *,
    opensearch: httpx.AsyncBaseTransport | None = None,
    zoekt: httpx.AsyncBaseTransport | None = None,
    **settings: Any,
) -> AsyncIterator[App]:
    """One process of the API: its engines, its store and its one decision cache. A transport
    given stands in for the one to that engine."""
    taps = q.Tapped(), q.Tapped()
    for tap, given in zip(taps, (opensearch, zoekt), strict=True):
        if given is not None:
            tap.inner = given  # type: ignore[assignment]
    engines = SearchEngines(
        OpenSearchClient(both.world.settings, taps[0]),
        both.world.alias,
        EMBEDDER,
        ZoektClient(both.code.settings(), taps[1]),
    )
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    factory = CountingFactory(connections_to(both.world.connect.url))
    recorder = Recorder(both.world.store)
    app = create_app(
        Settings(**{**WIDE_LIMITS, **settings}),
        {},
        authenticator=counting,
        mapping_provider=people(),
        connections=factory,
        engines=engines,
        store=recorder,
    )
    try:
        yield App(Reads(app, fake, counting), factory, recorder, *taps, serve=serving)
    finally:
        await engines.documents.aclose()
        await engines.code.aclose()


# ---- the items -----------------------------------------------------------------------------------


async def digest(store: ContentStore, content: str) -> str:
    return (await store.put(content.encode(), PLAIN)).content_hash


async def revisions(both: Both, asset: UUID, media_type: str, link_to: str, older: str) -> None:
    """Give the current revision its media type, and the asset an older fetched one, ``old``,
    with the text ``older``, and one that was not fetched, ``skipped``. Everybody could read ``old``
    in its time (M10-17), so nothing but what hides the item now hides it."""
    world = both.world
    await world.execute(
        "UPDATE asset_revisions SET media_type = %s WHERE asset_id = %s", media_type, asset
    )
    await world.execute(
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, media_type, "
        "canonical_url, crawl_status, reason) VALUES (%s, 'old', %s, %s, %s, 'fetched', NULL), "
        "(%s, 'skipped', NULL, NULL, NULL, 'skipped', 'denied')",
        asset,
        await digest(world.store, older),
        PLAIN,
        link_to,
        asset,
    )
    await world.execute(
        "INSERT INTO permission_evidence (asset_id, status, principals, read_at, revision_id) "
        "SELECT asset_id, 'known', '{public}', now() - interval '400 days', id "
        "FROM asset_revisions WHERE asset_id = %s AND source_revision = 'old'",
        asset,
    )


class Files(LeakWorld):
    """A file in both indexes for each condition, which ``/read`` can give lines of."""

    async def add(
        self, source: UUID, repo: int, title: str, path: str, body: str, link: str
    ) -> tuple[UUID, Shard | None]:
        asset, shard = await super().add(source, repo, title, path, body, link)
        await revisions(self.both, asset, PLAIN, link, f"before: {body}")
        return asset, shard


@dataclass
class Workbooks(LeakWorld):
    """A workbook in the document index for each condition, with a sheet name of its own. It is
    stored in parts as well (M10-15), where the ``leak`` fixture lowers the bound."""

    sheets: dict[UUID, str] = field(default_factory=dict)

    async def add(
        self, source: UUID, repo: int, title: str, path: str, body: str, link: str
    ) -> tuple[UUID, Shard | None]:
        sheet = canary("sheet")
        cells = SheetAnchor(sheet, 1, 1, 1, 1)
        document = Document("sheets", (Element("sheet", cells, None, "", None, ((body,),)),))
        asset = await self.both.world.add(source, path, document, title=title, path=path)
        await lower.describe(self.both, asset, title, link)
        await revisions(self.both, asset, WORKBOOK, link, f"before: {body}")
        self.sheets[asset] = sheet
        await make_parts(self.both.world.env, source)
        return asset, None

    async def _ghost_documents(self) -> None:
        """Those of the files are enough."""


@dataclass
class Hidden:
    """One hidden item: where it is, what it holds, and the ``range`` a citation of it names."""

    item: Item
    place: str
    shown: list[str]
    links: list[str] = field(default_factory=list)

    @property
    def condition(self) -> str:
        return self.item.condition

    @property
    def asset(self) -> UUID:
        return self.item.asset

    @property
    def name(self) -> str:
        return f"{self.condition} ({'file' if self.item.shard else 'workbook'})"


@dataclass
class ApiLeakWorld:
    both: Both
    files: Files
    workbooks: Workbooks
    hidden: list[Hidden] = field(default_factory=list)
    salt: str = field(default_factory=lambda: uuid4().hex)
    source_names: list[str] = field(default_factory=list)

    @property
    def visible(self) -> list[UUID]:
        return self.files.visible

    @property
    def main(self) -> UUID:
        return self.files.main

    @property
    def disabled(self) -> UUID:
        return self.files.disabled

    @property
    def outside(self) -> UUID:
        return self.files.outside

    def planned(self) -> list[UUID]:
        """The ids of the next items: two for each condition."""
        first = len(self.visible) + 1
        return [
            UUID(hashlib.md5(f"{self.salt}{number}".encode()).hexdigest())
            for number in range(first, first + 2 * len(CONDITIONS))
        ]

    async def add_hidden(self) -> None:
        """Every hidden item, where each may still be seen, and its relationships."""
        await self.files.add_hidden()
        await self.workbooks.add_hidden()
        assert len(await self.both.world.rows(_PARTS, list(self.workbooks.sheets))) >= 2 * len(
            self.workbooks.sheets
        )
        for item in self.files.hidden:
            self.hidden.append(Hidden(item, "lines=1", item.shown))
        for item in self.workbooks.hidden:
            item.marks["sheet"] = sheet = self.workbooks.sheets[item.asset]
            place = anchor_text(SheetAnchor(sheet, 1, 1, 1, 1))
            self.hidden.append(Hidden(item, place, item.shown))
        await self.record_links(resolved=True)

    async def hide(self) -> None:
        await self.files.hide()
        await self.workbooks.hide()

    async def _doc(self, asset: UUID) -> Doc:
        return Doc(asset, await q.revision_of(self.both.world, asset))

    async def record_links(self, *, resolved: bool) -> None:
        """The relationships. Visible: the first file names the second, and one page for each
        hidden item to come, which nothing resolves yet; the second names the third.

        ``resolved`` is what the hidden items add. The page named resolves to the item, which
        supports that edge with a row of its own; the item links to the first file, says that the
        second links to the third, and is named by its id in the third."""
        one, two, three = [await self._doc(asset) for asset in self.visible]
        pages = [url(f"later/{number:02d}") for number in range(2 * len(CONDITIONS))]
        linked = [each for each in self.hidden if each.condition not in STILL_THERE]
        targets = [await self._doc(each.asset) for each in linked] if resolved else []
        named = dict(zip(pages, targets, strict=False))
        async with self.both.world.connect() as conn:

            async def say(on: Doc, *claims: Any) -> None:
                done = await relationships.record(conn, on.ref, LINK, claims)
                assert done.status == "written"

            await say(
                one,
                link(one, url("second"), two),
                *[link(one, page, named.get(page), n=n) for n, page in enumerate(pages, start=2)],
            )
            await say(two, link(two, url("third"), three))
            if targets:
                await say(
                    three,
                    *[
                        link(three, f"asset:{x.asset_id}", x, n=n + 1)
                        for n, x in enumerate(targets)
                    ],
                )
            for each, page, x in zip(linked, pages, targets, strict=False):
                row, key, onward = canary("row"), canary("key"), canary("onward")
                each.links = [row, key, onward]
                await say(
                    x,
                    link(one, page, x, qualifier=row),
                    link(x, url(key), one, n=2),
                    link(two, url(onward), three, n=3),
                )

    async def marks(self) -> dict[Mark, str]:
        """Everything of the hidden part that nobody it is hidden from may get, with a name."""
        found: dict[Mark, str] = dict.fromkeys(self.source_names, "the name of a source")
        for each in self.hidden:
            for mark in [*each.item.marks.values(), *each.links]:
                found[mark] = each.name
        for ghost in self.files.ghosts:
            found |= dict.fromkeys(ghost.marks.values(), ghost.condition)
            found[ghost.asset] = ghost.condition
        found[self.disabled] = found[self.outside] = "a source"
        assets = [each.asset for each in self.hidden]
        for sql in _IDS:
            for (value,) in await self.both.world.rows(sql, assets):
                found[value if isinstance(value, UUID) else str(value)] = "an id or a digest"
        found |= {each.asset: each.name for each in self.hidden}
        return found

    async def disable_outside(self) -> None:
        await self.both.world.execute(
            "UPDATE sources SET enabled = false WHERE id = %s", self.outside
        )

    # The runs of the suite.

    def alice(self) -> Run:
        return Run("alice").over(self.main)

    def service(self) -> Run:
        return Run(SERVICE, kind="service")

    def control(self, each: Hidden) -> Run:
        """A run that may see ``each`` until it is hidden."""
        who = "dave" if CONDITIONS[each.condition].control == "dave" else "alice"
        return Run(who).over(self.main, self.disabled, self.outside)


_PARTS: Final = (
    "SELECT p.part_hash FROM extraction_parts p "
    "JOIN revision_extractions l ON l.extraction_id = p.extraction_id "
    "JOIN asset_revisions r ON r.id = l.revision_id WHERE r.asset_id = ANY(%s)"
)
_IDS: Final = (
    "SELECT id FROM asset_revisions WHERE asset_id = ANY(%s)",
    "SELECT content_hash::text FROM asset_revisions "
    "WHERE asset_id = ANY(%s) AND content_hash IS NOT NULL",
    "SELECT source_revision FROM asset_revisions "
    "WHERE asset_id = ANY(%s) AND length(source_revision) > 30",
    "SELECT id FROM permission_evidence WHERE asset_id = ANY(%s)",
    "SELECT collection_id FROM assets WHERE id = ANY(%s) AND collection_id IS NOT NULL",
    "SELECT l.extraction_id FROM revision_extractions l "
    "JOIN asset_revisions r ON r.id = l.revision_id "
    "WHERE r.asset_id = ANY(%s) AND l.extraction_id IS NOT NULL",
    _PARTS,
    "SELECT id FROM relationship_evidence WHERE evidence_asset_id = ANY(%s)",
    "SELECT id FROM relationships WHERE subject_asset_id = ANY(%s)",
)


async def build(both: Both, store: ContentStore) -> ApiLeakWorld:
    """The visible part alone. Every source exists, with the note of a complete pass."""
    world = both.world
    world.store = both.code.store = store  # type: ignore[assignment]
    main, disabled, outside = sources = [await both.code.source() for _ in range(3)]
    files = Files(both, "both", main, disabled, outside)
    made = ApiLeakWorld(both, files, Workbooks(both, "page", main, disabled, outside))
    await world.execute("CREATE SEQUENCE leak_ids")
    await world.execute(
        "ALTER TABLE assets ALTER COLUMN id "
        f"SET DEFAULT md5('{made.salt}' || nextval('leak_ids'))::uuid"
    )
    for source in sources:
        name = canary("source")
        made.source_names.append(name)
        await world.execute("UPDATE sources SET name = %s WHERE id = %s", name, source)
        await lower.note(both, source)
    for repo, (title, path, body) in enumerate(lower.VISIBLE, start=101):
        shown = f"https://example.test/visible/{repo}"
        asset, _ = await made.files.add(made.main, repo, title, path, body, shown)
        made.visible.append(asset)
    await made.files.index()
    await made.record_links(resolved=False)
    async with world.connect() as conn:
        await new_service(conn, SERVICE, sources[:2], (ALICE,))
    return made
