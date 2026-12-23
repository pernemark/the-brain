"""M09-12: ``related`` follows links across sources and shows conflicting evidence, over the real
pipeline (``sync``, ``reconcile``, ``extract``, link and inference jobs). Synthetic data only.

No test writes a relationship, evidence, revision or asset row; the only store write is a review
of evidence ids that ``related`` returned."""

from __future__ import annotations

from collections.abc import AsyncIterator

import psycopg
import pytest

from brain.core.content_store import ContentStore
from brain.extraction.anchors import LineAnchor
from brain.relationships import store
from brain.relationships.related_types import EMPTY, Related, RelatedEdge, RelatedEvidence
from brain.relationships.vocabulary_policy import EXPLICIT_METHODS, INFERRED_METHODS
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.relationships import pipeline_corpus as corpus
from tests.relationships.pipeline_world import PipelineWorld, pipeline_world, reader

pytestmark = pytest.mark.anyio


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PipelineWorld]:
    """A settled world in a database of its own."""
    with temporary_database(services.database_url()) as url:
        async with pipeline_world(url, monkeypatch) as made:
            await made.settle()
            yield made


def versions(edge: RelatedEdge) -> set[str | None]:
    return {row.qualifier for row in edge.evidence}


def explicit(found: PipelineWorld, result: Related) -> set[tuple[int, str, str, str, str | None]]:
    return {found.described(edge) for edge in result.edges if edge.predicate != "related_to"}


def candidate(found: PipelineWorld, result: Related) -> list[RelatedEdge]:
    """The ``related_to`` edges from the ticket to the limits page."""
    return [
        edge
        for edge in result.edges
        if edge.predicate == "related_to"
        and found.name(edge.subject_asset_id) == corpus.TICKET
        and found.name(edge.object_asset_id) == corpus.LIMITS
    ]


async def cited(store_: ContentStore, found: PipelineWorld, row: RelatedEvidence) -> str:
    """The lines of the row's anchor in the content of the revision it names."""
    ((content_hash, revision),) = await found.rows(
        "SELECT r.content_hash, r.id FROM assets a "
        "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.id = %s",
        row.asset.id,
    )
    assert row.asset.current_revision_id == revision
    lines = (await store_.get(content_hash)).decode().splitlines()
    anchor = row.anchor
    assert isinstance(anchor, LineAnchor)
    return "\n".join(lines[anchor.first - 1 : anchor.last])


async def review(found: PipelineWorld) -> RelatedEdge:
    """Confirm the ticket's ``embedding`` row and reject its ``co_reference`` row."""
    (edge,) = candidate(found, await found.related(corpus.LIMITS))
    rows = {row.method: row.id for row in edge.evidence}
    async with await psycopg.AsyncConnection.connect(found.url, autocommit=True) as conn:
        assert await store.set_review(conn, rows["embedding"], "confirmed")
        assert await store.set_review(conn, rows["co_reference"], "rejected")
    return edge


async def test_related_follows_links_across_four_sources(world: PipelineWorld) -> None:
    result = await world.related(corpus.README, depth=3)

    readme, ticket, api = corpus.README, corpus.TICKET, corpus.API
    sql, limits = corpus.MIGRATION, corpus.LIMITS
    assert explicit(world, result) == {
        (1, readme, "mentions", "issue:ABC-7", ticket),
        (1, readme, "links_to", f"loc:{sql}", sql),
        (1, readme, "links_to", f"loc:{api}", api),
        (1, readme, "links_to", "rel:/docs/a.md", None),
        (1, readme, "links_to", f"url:{corpus.BRANCH_URL}", None),
        (2, ticket, "links_to", f"url:{corpus.LIMITS_URL}", limits),
        (2, ticket, "links_to", f"url:{corpus.GUIDE_URL}", corpus.GUIDE),
        (2, ticket, "links_to", f"url:{corpus.GLOSSARY_URL}", None),
        (2, api, "defines", "api:GET /orders", None),
        (2, api, "uses", corpus.COMPONENT, corpus.COMMON),
        (2, sql, "defines", "sql:public.orders", None),
        (2, sql, "defines", "sql:public.orders.id", None),
        (2, sql, "defines", "sql:public.orders.total", None),
        (2, sql, "defines", "sql:public.line", None),
        (2, sql, "defines", "sql:public.line.order_id", None),
        (2, sql, "depends_on", "sql:public.orders", None),
        (2, sql, "uses", "sql:public.orders", None),
        (2, sql, "uses", "sql:public.orders.id", None),
        (3, limits, "links_to", f"url:{corpus.GUIDE_URL}", corpus.GUIDE),
        (3, limits, "links_to", f"url:{corpus.GLOSSARY_URL}", None),
        (3, limits, "mentions", "github:octo/platform#12", corpus.ISSUE_12),
        (3, corpus.COMMON, "defines", corpus.COMPONENT, None),
    }
    assert result.root is not None
    assert result.nodes[0] == result.root
    assert world.name(result.root.id) == readme
    seen = {node.source_id for node in result.nodes}
    assert seen == set(world.sources.values())
    assert not result.more

    methods: set[str] = set()
    for root in (corpus.README, corpus.POM, corpus.LIMITS):
        walk = await world.related(root, depth=3)
        methods.update(row.method for edge in walk.edges for row in edge.evidence)
    assert methods == (EXPLICIT_METHODS - {"scip"}) | INFERRED_METHODS


async def test_conflicting_versions_are_shown_from_the_other_source(world: PipelineWorld) -> None:
    result = await world.related(corpus.LIB_POM)

    edge = world.edge(result, corpus.POM, "maven:org.example:lib")
    assert (edge.predicate, world.name(edge.object_asset_id)) == ("depends_on", corpus.LIB_POM)
    assert result.root is not None
    assert edge.object_asset_id == result.root.id
    assert sorted(row.qualifier or "" for row in edge.evidence) == ["1.2", "1.3"]
    (conflict,) = result.conflicts
    assert (conflict.kind, conflict.relationship_ids) == ("qualifier", (edge.id,))
    assert set(conflict.evidence_ids) == {row.id for row in edge.evidence}

    walk = await world.related(corpus.README, depth=3)
    total = world.edge(walk, corpus.MIGRATION, "sql:public.orders.total")
    assert len(versions(total)) == 2
    (shown,) = walk.conflicts
    assert (shown.kind, shown.relationship_ids) == ("qualifier", (total.id,))


async def test_shown_evidence_cites_its_lines(world: PipelineWorld) -> None:
    edge = world.edge(await world.related(corpus.LIB_POM), corpus.POM, "maven:org.example:lib")
    assert len(edge.evidence) == 2
    for row in edge.evidence:
        text = await cited(world.env.store, world, row)
        assert "<version>" in text
        assert f">{row.qualifier}<" in text
        assert row.asset.canonical_url == corpus.github(corpus.POM, corpus.XML, "").url

    walk = await world.related(corpus.README, depth=2)
    for subject, key, words, url in (
        (corpus.README, "issue:ABC-7", "ABC-7", corpus.README_ITEM.url),
        (
            corpus.TICKET,
            f"url:{corpus.LIMITS_URL}",
            corpus.LIMITS_URL,
            "https://tracker.example.org/browse/ABC-7",
        ),
    ):
        (row,) = world.edge(walk, subject, key).evidence
        assert words in await cited(world.env.store, world, row)
        assert row.asset.canonical_url == url


async def test_a_disputed_candidate_shows_both_reviews(world: PipelineWorld) -> None:
    before = await world.related(corpus.LIMITS)
    (edge,) = candidate(world, before)
    assert edge.inferred
    assert sorted((row.method, row.review_status) for row in edge.evidence) == [
        ("co_reference", "candidate"),
        ("embedding", "candidate"),
    ]
    assert before.conflicts == ()

    await review(world)

    for _ in range(2):  # the second time after another settle with nothing new at the sources
        after = await world.related(corpus.LIMITS)
        (shown,) = candidate(world, after)
        assert sorted((row.method, row.review_status) for row in shown.evidence) == [
            ("co_reference", "rejected"),
            ("embedding", "confirmed"),
        ]
        (conflict,) = after.conflicts
        assert (conflict.kind, conflict.relationship_ids) == ("review", (edge.id,))
        assert set(conflict.evidence_ids) == {row.id for row in shown.evidence}
        await world.settle()


async def test_unfollowed_links_are_shown_unresolved(world: PipelineWorld) -> None:
    result = await world.related(corpus.README)

    for key in ("rel:/docs/a.md", f"url:{corpus.BRANCH_URL}"):
        edge = world.edge(result, corpus.README, key)
        assert edge.object_asset_id is None
        (row,) = edge.evidence
        assert world.name(row.asset.id) == corpus.README
        assert isinstance(row.anchor, LineAnchor)


async def test_permission_evidence_of_a_sync_decides(world: PipelineWorld) -> None:
    await review(world)
    outsider = reader("github", "web")

    walk = await world.related(corpus.README, subject=outsider, depth=3)
    assert world.edge(walk, corpus.README, "issue:ABC-7").object_asset_id is None
    hidden = {world.sources["tracker"], world.sources["docs"]}
    assert not {node.source_id for node in walk.nodes} & hidden
    assert not {row.asset.source_id for edge in walk.edges for row in edge.evidence} & hidden
    assert not any(edge.hop > 1 and edge.predicate == "links_to" for edge in walk.edges)
    assert await world.related(corpus.TICKET, subject=outsider) == EMPTY
    limits = await world.related(corpus.LIMITS, subject=outsider)
    assert limits.root is not None
    assert limits.edges
    assert not [e for e in limits.edges if e.predicate == "related_to"]
    assert limits.conflicts == ()

    link = f"url:{corpus.LIMITS_URL}"
    docs = world.backends["docs"]
    docs.set_permissions(corpus.LIMITS, ())
    await world.run("reconcile", "docs")

    ticket = await world.related(corpus.TICKET)
    assert world.edge(ticket, corpus.TICKET, link).object_asset_id is None
    assert not [e for e in ticket.edges if e.predicate == "related_to"]
    assert await world.related(corpus.LIMITS) == EMPTY

    docs.set_permissions(corpus.LIMITS, ("web:group/all",))
    await world.run("reconcile", "docs")

    ticket = await world.related(corpus.TICKET)
    assert world.name(world.edge(ticket, corpus.TICKET, link).object_asset_id) == corpus.LIMITS


async def test_a_target_that_appears_or_goes_is_followed_by_its_own_sync(
    world: PipelineWorld,
) -> None:
    glossary = f"url:{corpus.GLOSSARY_URL}"
    limits = f"url:{corpus.LIMITS_URL}"

    world.put("docs", corpus.GLOSSARY_ITEM)
    await world.run("sync", "docs")

    result = await world.related(corpus.TICKET)
    edge = world.edge(result, corpus.TICKET, glossary)
    assert world.name(edge.object_asset_id) == corpus.GLOSSARY
    before = world.edge(result, corpus.TICKET, limits)
    assert world.name(before.object_asset_id) == corpus.LIMITS

    world.backends["docs"].delete(corpus.LIMITS)
    await world.run("sync", "docs")

    after = world.edge(await world.related(corpus.TICKET), corpus.TICKET, limits)
    assert after.object_asset_id is None
    assert (after.id, after.evidence) == (before.id, before.evidence)


async def test_two_definitions_are_never_chosen_between(world: PipelineWorld) -> None:
    key = "maven:org.example:lib"

    world.put("orders", corpus.OTHER_POM_ITEM)
    await world.run("sync", "orders")

    assert world.edge(await world.related(corpus.POM), corpus.POM, key).object_asset_id is None
    for definer, version in ((corpus.LIB_POM, "1.3"), (corpus.OTHER_POM, "2.0")):
        result = await world.related(definer)
        own = world.edge(result, definer, key)
        assert own.predicate == "defines"
        assert versions(own) == {version}

    world.backends["orders"].delete(corpus.OTHER_POM)
    await world.run("sync", "orders")

    result = await world.related(corpus.POM)
    edge = world.edge(result, corpus.POM, key)
    assert world.name(edge.object_asset_id) == corpus.LIB_POM
    assert [conflict.kind for conflict in result.conflicts] == ["qualifier"]

    world.put("orders", corpus.github(corpus.POM, corpus.XML, corpus.ORDERS_POM_ONE_VERSION))
    await world.run("sync", "orders")

    result = await world.related(corpus.POM)
    assert versions(world.edge(result, corpus.POM, key)) == {"1.3"}
    assert result.conflicts == ()
