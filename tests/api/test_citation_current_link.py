"""A citation shows the current link of an item whose revision did not change (M10-12, issue #426).

The real sync with the fake connector, on real PostgreSQL, then ``GET /related`` and
``GET /search`` with scripted engines. Synthetic data only. The test numbers in the docstrings are
the acceptance criteria of ``docs/work/M10-12.md``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

import pytest

from brain.api import cited_calc, envelope
from brain.api.citation_policy import captured_text
from brain.api.run_identity import RunContext
from brain.core.connector_api import FetchedItem, ItemRef, Source
from brain.core.principals import Subject, parse_principal
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import LineAnchor
from brain.permissions.revision_facts import RevisionFacts
from brain.permissions.scope_policy import EffectiveScope
from brain.relationships import store
from brain.relationships.claims import Claim, RevisionRef
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.search_support import EVE, SearchWorld, search_world
from tests.core.engine_support import HookedConnector, Rig, make_rig
from tests.permissions.revision_support import TEAM, add_revision, new_world
from tests.permissions.support import grant
from tests.search import query_support as q
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio


class Linking(HookedConnector):
    """The fake connector, with the link of an item chosen by the test."""

    def __init__(self, backend: Any, **kwargs: Any) -> None:
        super().__init__(backend, **kwargs)
        self.links: dict[str, str] = {}

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        return replace(item, canonical_url=self.links[item_ref.external_id])


@dataclass
class Synced:
    world: SearchWorld
    rig: Rig
    asset: UUID

    def link(self, value: str) -> None:
        assert isinstance(self.rig.connector, Linking)
        self.rig.connector.links["doc"] = value

    async def revision(self) -> tuple[UUID, str]:
        ((revision, fetched),) = await self.rig.rows(
            "SELECT r.id, r.fetched_at FROM assets a JOIN asset_revisions r "
            "ON r.id = a.current_revision_id WHERE a.id = %s",
            self.asset,
        )
        return revision, captured_text(fetched)

    async def index(self) -> None:
        """What the scripted node holds, and one edge whose evidence is the item itself."""
        revision, _ = await self.revision()
        self.world.node.revisions[self.asset] = revision
        self.world.node.keyword = q.found([q.candidate(self.asset, revision, 0)])
        claim = Claim(
            self.asset,
            "links_to",
            "url:https://example.test/key",
            None,
            LineAnchor(1, 1),
            "link",
            None,
            None,
        )
        async with self.world.world.connect() as conn:
            done = await store.record(
                conn, RevisionRef(self.asset, revision), frozenset({"link"}), [claim]
            )
        assert done.status != "stale"

    async def answers(self, who: str = "alice") -> tuple[Any, Any]:
        related = await self.world.reads.get(
            f"/related/{self.asset}", self.world.reads.token("user", who)
        )
        search = await self.world.search(who=who)
        return related, search

    async def cited(self, link: str, revision: tuple[UUID, str]) -> None:
        related, search = await self.answers()
        assert related.status_code == 200, related.text
        assert search.status_code == 200, search.text
        (node,) = related.json()["results"]
        (hit,) = search.json()["results"]
        ((support,),) = [edge["support"] for edge in related.json()["edges"]]
        for citation in (node["citation"], hit["citation"], support["citation"]):
            assert (citation["link"], citation["revision_id"], citation["captured_at"]) == (
                link,
                str(revision[0]),
                revision[1],
            )
        assert support["citation"]["anchor"] == anchor_text(LineAnchor(1, 1))

    async def absent_for_eve(self, *links: str) -> None:
        related, search = await self.answers("eve")
        assert related.status_code == 404
        assert search.status_code == 200
        assert search.json()["results"] == []
        for response in (related, search):
            assert not any(link in response.text for link in links)


@pytest.fixture
async def synced() -> AsyncIterator[Synced]:
    async with (
        search_world() as world,
        make_rig(world.world.connect.url, connector_cls=Linking) as rig,
    ):
        group = rig.principal("readers")
        world.reads.configure(
            mapping_provider=FakeMappingProvider(direct={"alice": [group], "eve": [EVE]})
        )
        made = Synced(world, rig, UUID(int=0))
        made.link(OLD)
        rig.backend.add("doc", "docs/doc.txt", b"one", principals=[group])
        await rig.sync()
        made.asset = (await rig.asset("doc"))[0]
        yield made


OLD = "https://example.test/old-name"
NEW = "https://example.test/new-name"


async def test_a_renamed_item_at_the_same_revision_is_cited_with_its_new_link(
    synced: Synced,
) -> None:
    """1, 5 and 6."""
    first = await synced.revision()
    await synced.index()
    await synced.cited(OLD, first)
    await synced.absent_for_eve(OLD, NEW)

    synced.link(NEW)
    synced.rig.backend.rename("doc", "docs/renamed.txt")
    await synced.rig.sync()

    assert await synced.revision() == first
    await synced.cited(NEW, first)
    await synced.absent_for_eve(OLD, NEW)


async def test_content_back_at_its_first_revision_is_cited_with_its_new_link(
    synced: Synced,
) -> None:
    """1: the first revision is current again, and keeps the link it was captured with."""
    first = await synced.revision()
    synced.rig.backend.change("doc", b"two")
    await synced.rig.sync()
    assert (await synced.revision())[0] != first[0]

    synced.link(NEW)
    synced.rig.backend.change("doc", b"one")
    await synced.rig.sync()
    await synced.index()

    assert await synced.revision() == first
    await synced.cited(NEW, first)


async def test_a_pinned_older_revision_links_to_where_the_item_is_now() -> None:
    """3, as M10-18 decision 1 has it."""
    async with search_world() as world, world.world.connect() as conn:
        made = await new_world(conn)
        asset = await made.visible()
        await conn.execute("UPDATE assets SET canonical_url = %s WHERE id = %s", (NEW, asset))
        for name, link in (("old", OLD), ("now", "https://example.test/captured")):
            await add_revision(conn, asset, name, link=link)
            await grant(conn, asset, [TEAM])
        links = []
        for name in ("old", "now"):
            facts = await made.pinned(asset, name)
            assert isinstance(facts, RevisionFacts)
            context = RunContext(
                Subject("user", "synthetic", [parse_principal(ALICE)]),
                EffectiveScope(frozenset({made.source}), frozenset(), False),
                (),
            )
            (result,) = envelope.build(context, [cited_calc.item(facts)]).results
            links.append(result.citation.link)
        assert links == [NEW, NEW]
