"""``GET /related/{id}`` over the graphs of M09-11 (M10-6 criterion 5 and decision 6). Real
PostgreSQL. SYNTHETIC DATA ONLY.

The oracle is the one of ``tests.relationships.leak.oracle``, on whole answers: with the hidden
part in the store and hidden, and with it taken out of the store, the answer is one and the same.
``sam`` holds ``readers`` and ``editors``.

Not all cells of the lower matrix are asked again: every role at every hop with a revoked grant at
the depths 1 to 3, and every condition for every role at hop 2 at depth 3. No route can change the
rest, which ``tests/relationships/leak/test_matrix.py`` asks in full.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.api import envelope
from brain.api.app import create_app
from brain.config import Settings
from brain.core import service_identities
from brain.relationships import store
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.leak.oracle import Seen, Watch, every_log, missing
from tests.api.leak.surface import HttpSurface, Question, Run, read, related
from tests.api.leak.world import NEVER
from tests.api.read_support import WIDE_LIMITS, Reads
from tests.api.run_support import CountingAuthenticator, connections_to, new_service
from tests.relationships.leak.cases import (
    EVIDENCE_ROLES,
    GENERAL,
    HOPS,
    ROLES,
    Case,
    build_case,
    build_root_case,
    matrix,
)
from tests.relationships.leak.graph_corpus import (
    EDITORS,
    EMBEDDING,
    OTHERS,
    READERS,
    Graph,
    link,
    new_canary,
    url,
)
from tests.relationships.leak.oracle import Scenario
from tests.relationships.leak.scenarios import OnH
from tests.relationships.leak.test_counts_and_paging import VISIBLE, ladder
from tests.relationships.link_world import MARKDOWN, LinkWorld
from tests.relationships.support import AConn, new_enabled_source, scalar

pytestmark = pytest.mark.anyio

CELLS = [cell for cell in matrix() if cell[2] == 2 or cell[1] in ("revoked", "rejected")]
SAM, SERVICE = Run("sam"), "graph-indexer"


class NoStore:
    """No case of this file reads a blob."""

    async def get(self, key: str, /) -> bytes:
        raise AssertionError(key)


@asynccontextmanager
async def watching(db: str) -> AsyncIterator[Watch]:
    """The routes over the database at ``db``, one process."""
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    app = create_app(
        Settings(**WIDE_LIMITS),
        {},
        authenticator=counting,
        mapping_provider=FakeMappingProvider(
            direct={"sam": [READERS, EDITORS], "olga": [READERS, EDITORS, OTHERS]}
        ),
        connections=connections_to(db),
        store=NoStore(),
    )
    with every_log() as log:
        yield Watch(HttpSurface(Reads(app, fake, counting)), log)


@pytest.fixture
async def watch(migrated_database_url: str) -> AsyncIterator[Watch]:
    async with watching(migrated_database_url) as made:
        yield made


@pytest.fixture
async def graphs(migrated_database_url: str) -> AsyncIterator[AConn]:
    """An autocommit connection to the database ``watch`` asks: every graph has its own sources."""
    async with await psycopg.AsyncConnection.connect(migrated_database_url, autocommit=True) as c:
        yield c


async def cite(conn: AConn, *sources: UUID) -> None:
    """The graphs of M09-11 have no links, and what has no link is never shown (M10-5)."""
    await conn.execute(
        b"UPDATE assets SET canonical_url = 'https://example.test/' || path "
        b"WHERE source_id = ANY(%s)",
        (list(sources),),
    )
    await conn.execute(
        b"INSERT INTO coverage_sources (source_id, partial, finished_at) "
        b"SELECT unnest(%s::uuid[]), false, now()",
        (list(sources),),
    )


def questions(root: UUID, limit: str = "200") -> list[Question]:
    return [related(root, depth=depth, limit=limit) for depth in ("1", "2", "3")]


def canaries(graph: Graph) -> list[str]:
    return graph.part.all_canaries()


async def differential(
    watch: Watch,
    case: Scenario,
    on: Run,
    off: Run,
    asked: list[Question],
    unseen: Collection[str] = (),
) -> tuple[list[Seen], list[Seen], list[Seen]]:
    """``case`` as built and seen; hidden and in the store, which is what is given back second;
    and hidden and out of the store, which must be the same. ``unseen`` are the canaries that no
    answer shows, even to who may see the item."""
    watch.marks = {}
    shown = await watch.all(off, asked)
    await case.switch_on()
    part = case.graph.part
    watch.marks = {mark: mark for mark in canaries(case.graph)}
    watch.marks |= {value: str(value) for value in await case.graph.hidden_ids()}
    assert watch.marks
    hidden = await watch.all(on, asked)
    await case.remove()
    gone = await watch.all(on, asked)
    assert [seen.answer.body for seen in hidden] == [seen.answer.body for seen in gone]
    assert hidden == gone
    texts, ids = part.shown_by_control(3)
    whole = shown[-1].answer.text
    # The rows and edges have no id in an answer; a relationship is seen by its key.
    assets = [value for value, _ in part.assets if value in ids]
    missed = [v for v in [*texts, *map(str, assets)] if v not in whole and v not in unseen]
    assert missed == [], "the control does not show the hidden part"
    await case.switch_off()
    again = await watch.all(off, asked)
    assert again[-1].answer.body != shown[-1].answer.body
    return shown, hidden, again


async def runs(case: Case) -> tuple[Run, Run]:
    """The run once the condition is on, and before."""
    both = SAM.over(case.main, case.tsrc)
    if case.condition == "out_of_scope":
        return SAM.over(case.main), both
    if case.condition == "scope_sources":  # a service, whose entitlement loses the source
        await new_service(case.graph.conn, SERVICE, [case.main, case.tsrc], (READERS, EDITORS))
        run = Run(SERVICE, kind="service").over(case.main, case.tsrc)
        switch = case.switch_on

        async def narrowed() -> None:
            await switch()
            await service_identities.set_sources(case.graph.conn, SERVICE, [case.main])

        case.switch_on = narrowed  # type: ignore[method-assign]
        return run, run
    return both, both


async def unshown(case: Case) -> list[str]:
    """The canaries that the route shows to nobody: the title of an item that only supports an
    edge, which is cited there by its link, and the qualifier of an inferred row."""
    if case.role not in (*EVIDENCE_ROLES, "rejected_only"):
        return []
    supports = case.extra["e"] if case.role == "rejected_only" else case.target
    query = "SELECT title FROM assets WHERE id = %s"
    title = str(await scalar(case.graph.conn, query, (supports.asset_id,)))
    if case.role != "rejected_only":
        return [title]
    return [title, next(mark for mark in canaries(case.graph) if "-qual-" in mark)]


@pytest.mark.parametrize("cell", CELLS, ids=lambda cell: f"{cell[0]}-{cell[1]}-hop{cell[2]}")
async def test_a_hidden_part_changes_no_answer(
    graphs: AConn, watch: Watch, cell: tuple[str, str, int]
) -> None:
    case = await build_case(graphs, *cell)
    await cite(graphs, case.main, case.tsrc)
    on, off = await runs(case)
    if case.condition == "scope_sources":
        restore = case.switch_off

        async def widened() -> None:
            await restore()
            await service_identities.set_sources(graphs, SERVICE, [case.main, case.tsrc])

        case.switch_off = widened  # type: ignore[method-assign]
    asked = questions(case.root.asset_id)
    if cell[1] not in ("revoked", "rejected"):
        asked = asked[-1:]
    _, hidden, _ = await differential(watch, case, on, off, asked, await unshown(case))
    counts = [len(json.loads(seen.answer.body)["edges"]) for seen in hidden]
    assert counts == sorted(set(counts)), "each depth shows more"
    assert counts[0] >= 2, "the visible path and its siblings are there"


def test_every_role_condition_and_hop_is_asked() -> None:
    assert {cell[0] for cell in CELLS} == set(ROLES)
    assert {cell[1] for cell in CELLS} >= set(GENERAL)
    for role in ROLES:
        assert {cell[2] for cell in CELLS if cell[0] == role} == set(HOPS)


@pytest.mark.parametrize("condition", GENERAL)
async def test_a_hidden_root_is_the_404(graphs: AConn, watch: Watch, condition: str) -> None:
    case = await build_root_case(graphs, condition)
    await cite(graphs, case.main, case.tsrc)
    on, off = await runs(case)
    root = case.root.asset_id
    shown = await watch.all(off, questions(root))
    assert [len(json.loads(seen.answer.body)["edges"]) for seen in shown] == [1, 2, 2]
    await case.switch_on()
    watch.marks = {mark: mark for mark in canaries(case.graph)}
    hidden = await watch.all(on, questions(root))
    never = await watch.all(on, questions(NEVER))
    assert all(map(missing, never))
    assert hidden == never
    assert missing(await watch.ask(on, read(root)))


# ---- counts, conflicts, the size cut -------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, VISIBLE - 1, VISIBLE, 200])
async def test_more_is_of_the_visible_edges(graphs: AConn, watch: Watch, limit: int) -> None:
    """Nine hidden edges stand before, between and after the visible six in the store's order."""
    scenario = await ladder(graphs)
    await cite(graphs, *scenario.graph.sources)
    run = SAM.over(*scenario.graph.sources)
    root = scenario.root.asset_id
    asked = questions(root, str(limit))
    watch.marks = {}
    await scenario.switch_on()
    watch.marks = {mark: mark for mark in canaries(scenario.graph)}
    watch.marks |= {value: str(value) for value in await scenario.graph.hidden_ids()}
    hidden = await watch.all(run, asked)
    await scenario.remove()
    assert await watch.all(run, asked) == hidden
    bodies = [json.loads(seen.answer.body) for seen in hidden]
    assert [(len(body["edges"]), body["more"]) for body in bodies] == [
        (min(limit, there), limit < there) for there in (2, 4, 6)
    ]


async def test_a_hidden_conflict_is_none(graphs: AConn, watch: Watch) -> None:
    """A second parent, a second version and a contradicting review, each supported by the hidden
    item alone: no conflict, no row, no count of either."""
    graph = Graph(graphs)
    graph.sources = [await new_enabled_source(graphs)]
    source = graph.sources[0]
    root, one, two, seer = [await graph.doc(source, name) for name in ("root", "p1", "p2", "seer")]
    h = await graph.doc(source, "h", hidden_hop=1)
    qualifier = new_canary("qual")
    graph.part.canaries.append((qualifier, 1))
    lib, near = "maven:example:lib", url("near")
    graph.say(root, link(root, url("p1"), one, predicate="has_parent"))
    graph.say(h, link(root, url("p2"), two, predicate="has_parent"))
    graph.say(root, link(root, lib, None, predicate="depends_on", qualifier="1.0", n=2))
    graph.say(h, link(root, lib, None, predicate="depends_on", qualifier=qualifier, n=2))
    graph.say(seer, link(root, near, None, predicate="related_to", method="embedding"), EMBEDDING)
    graph.say(h, link(root, near, None, predicate="related_to", method="embedding"), EMBEDDING)
    await graph.flush()
    await cite(graphs, source)
    scenario = OnH(graph, root, h)
    await scenario.hide(root, url("p2"), 1)
    await scenario.hide_row(root, lib, 1)
    rejected = await scenario.hide_row(root, near, 1)
    (confirmed,) = await graph.rows(await graph.rel(root, near), seer)
    assert await store.set_review(graphs, confirmed, "confirmed")
    assert await store.set_review(graphs, rejected, "rejected")
    graph.part.assets = []  # the item itself is no node: it is seen by its rows
    graph.part.canaries = [(qualifier, 1)]
    run = SAM.over(source)
    shown, hidden, _ = await differential(watch, scenario, run, run, questions(root.asset_id))
    kinds = [{c["kind"] for c in json.loads(seen.answer.body)["conflicts"]} for seen in shown]
    assert kinds == [{"cardinality", "qualifier", "review"}] * 3
    assert [json.loads(seen.answer.body)["conflicts"] for seen in hidden] == [[]] * 3


async def test_more_support_counts_visible_rows(graphs: AConn, watch: Watch) -> None:
    """Twenty visible rows fill an edge; a hidden one more does not say that there is more."""
    graph = Graph(graphs)
    graph.sources = [await new_enabled_source(graphs)]
    source = graph.sources[0]
    root, target = await graph.doc(source, "root"), await graph.doc(source, "target")
    h = await graph.doc(source, "h", hidden_hop=1)
    for n in range(1, 21):
        graph.say(root, link(root, url("target"), target, n=n))
    graph.say(h, link(root, url("target"), target))
    await graph.flush()
    await cite(graphs, source)
    scenario = OnH(graph, root, h)
    await scenario.hide_row(root, url("target"), 1)
    run, asked = SAM.over(source), related(root.asset_id)
    shown = json.loads((await watch.ask(run, asked)).answer.body)
    assert [edge["more_support"] for edge in shown["edges"]] == [True]
    await scenario.switch_on()
    hidden = await watch.ask(run, asked)
    await scenario.remove()
    assert await watch.ask(run, asked) == hidden
    (edge,) = json.loads(hidden.answer.body)["edges"]
    assert (len(edge["support"]), edge["more_support"]) == (20, False)


async def test_an_answer_cut_by_its_size_is_cut_by_what_it_shows(
    graphs: AConn, watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = await ladder(graphs)
    await cite(graphs, *scenario.graph.sources)
    run = SAM.over(*scenario.graph.sources)
    asked = related(scenario.root.asset_id, depth="3")
    await scenario.switch_on()
    whole = await watch.ask(run, asked)
    size = len(whole.answer.body)
    hidden = []
    for bound in (size, size - 1, size // 2):
        monkeypatch.setattr(envelope, "MAX_BODY_BYTES", bound)
        hidden.append(await watch.ask(run, asked))
    assert hidden[0] == whole
    cut = [json.loads(seen.answer.body) for seen in hidden]
    assert [len(body["edges"]) for body in cut] == [VISIBLE, VISIBLE // 2, 1]
    assert [body["more"] for body in cut] == [False, True, True]
    await scenario.remove()
    for bound, seen in zip((size, size - 1, size // 2), hidden, strict=True):
        monkeypatch.setattr(envelope, "MAX_BODY_BYTES", bound)
        assert await watch.ask(run, asked) == seen


# ---- the accepted bit ----------------------------------------------------------------------------


def without_length(seen: Seen) -> list[tuple[bytes, bytes]]:
    return [each for each in seen.answer.headers if each[0].lower() != b"content-length"]


async def test_the_accepted_bit_of_a_hidden_candidate(db_url: str) -> None:
    """ACCEPTED (M09-8, "A hidden second candidate"; M10-5 decision 11): a link stays unresolved
    when two items stand at its address, also for a caller who may see one of them only. This pins
    how large that is: the two answers differ in the ``object`` of that edge and in nothing else.
    The links are resolved by the real job."""
    world = LinkWorld(db_url)
    address = f"https://example.org/{uuid4().hex}"
    repo, web, other = [await world.connector(kind) for kind in ("github", "web", "web")]

    async def item(source: UUID, path: str, text: str, address: str, principal: str) -> UUID:
        asset, _ = await world.page(
            source, path, text, media_type=MARKDOWN, url=address, title=f"Title of {path}"
        )
        await world.execute(
            "WITH e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
            "VALUES (%s, 'known', %s, now()) RETURNING id, asset_id) UPDATE assets "
            "SET current_evidence_id = e.id FROM e WHERE assets.id = e.asset_id",
            asset,
            [principal],
        )
        return asset

    own = "https://example.org/root"
    root = await item(repo, "org/repo/root.md", f"[one]({address})\n", own, READERS)
    target = await item(web, "example.org/one", f"[back]({own})\n", address, READERS)
    await world.execute(
        "INSERT INTO coverage_sources (source_id, partial, finished_at) "
        "SELECT id, false, now() FROM sources"
    )
    await world.sync(web, other, repo)
    async with watching(db_url) as watch:
        asked = questions(root)
        before = await watch.all(SAM, asked)
        marks = [new_canary("path"), new_canary("text"), new_canary("name")]
        second = await item(other, f"example.org/{marks[0]}", marks[1], address, OTHERS)
        await world.execute("UPDATE sources SET name = %s WHERE id = %s", marks[2], other)
        await world.sync(other)
        watch.marks = {mark: mark for mark in marks} | {second: "candidate", other: "its source"}
        after = await watch.all(SAM, asked)
        watch.marks = {}
        control = json.loads((await watch.ask(Run("olga"), related(second))).answer.body)
    assert [result["asset"] for result in control["results"]] == [str(second)]
    key = f"url:{address}"
    for first, last in zip(before, after, strict=True):
        assert (last.answer.status, last.lines) == (first.answer.status, first.lines)
        assert without_length(last) == without_length(first)
        resolved, unresolved = json.loads(first.answer.body), json.loads(last.answer.body)
        (there,) = [edge for edge in resolved["edges"] if edge["key"] == key]
        (here,) = [edge for edge in unresolved["edges"] if edge["key"] == key]
        assert (there["object"], here["object"]) == (str(target), None)
        here["object"] = there["object"]
        assert unresolved == resolved
