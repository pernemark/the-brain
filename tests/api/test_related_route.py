"""``GET /related/{asset_id}`` through ``create_app`` on real PostgreSQL (M10-5).

Synthetic data only. The test numbers in the docstrings are the acceptance criteria of
``docs/work/M10-5.md``. User ``a`` holds ``readers``; ``w`` holds ``readers`` and ``others``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.api import envelope, related_route
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import LineAnchor
from brain.relationships import store
from brain.relationships.claims import Claim, RevisionRef
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.read_support import (
    INVALID_REQUEST_BODY,
    NOT_FOUND_BODY,
    CountingFactory,
    Reads,
    pool_settings,
    reads_app,
)
from tests.api.run_support import UNAVAILABLE_BODY, new_service, raw
from tests.relationships.support import AConn, grant, new_enabled_source, scalar

pytestmark = pytest.mark.anyio

READERS = "github:team/readers"
OTHERS = "github:team/others"
NEVER = UUID("00000000-0000-4000-8000-00000000dead")
FETCHED = datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC)
CANARY = "LEAK-CANARY-M10-5"
ALL_METHODS = frozenset({"link", "embedding"})


def link(name: object) -> str:
    return f"https://example.test/{name}"


def key(name: object) -> str:
    return f"url:https://example.test/key/{name}"


@dataclass
class Doc:
    asset_id: UUID
    revision_id: UUID
    source_id: UUID

    @property
    def id(self) -> str:
        return str(self.asset_id)


@dataclass
class World:
    conn: AConn
    reads: Reads
    source: UUID
    docs: dict[str, Doc] = field(default_factory=dict)

    async def new_source(self, *, partial: bool | None = False) -> UUID:
        """A source whose latest pass was complete, partial, or none at all (``None``)."""
        source = await new_enabled_source(self.conn)
        await self.note(source, partial)
        return source

    async def note(self, source: UUID, partial: bool | None) -> None:
        await self.conn.execute("DELETE FROM coverage_sources WHERE source_id = %s", (source,))
        if partial is not None:
            await self.conn.execute(
                "INSERT INTO coverage_sources (source_id, partial, finished_at) "
                "VALUES (%s, %s, now())",
                (source, partial),
            )

    async def doc(
        self,
        name: str,
        *,
        source: UUID | None = None,
        groups: Sequence[str] = (READERS,),
        linked: bool = True,
        path: str | None = None,
        title: str | None = None,
        asset_id: UUID | None = None,
        revision_id: UUID | None = None,
        revision_link: str | None = None,
    ) -> Doc:
        source = source or self.source
        asset_id = asset_id or uuid4()
        revision_id = revision_id or uuid4()
        await self.conn.execute(
            "INSERT INTO assets (id, source_id, external_id, path, title, canonical_url) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (
                asset_id,
                source,
                f"x-{name}-{asset_id}",
                path or f"docs/{name}.md",
                title or f"Title {name}",
                link(name) if linked else None,
            ),
        )
        await self.conn.execute(
            "INSERT INTO asset_revisions (id, asset_id, source_revision, content_hash, "
            "crawl_status, canonical_url, fetched_at) VALUES (%s, %s, %s, %s, 'fetched', %s, %s)",
            (revision_id, asset_id, f"rev-{name}", "0" * 64, revision_link, FETCHED),
        )
        await self.conn.execute(
            "UPDATE assets SET current_revision_id = %s WHERE id = %s", (revision_id, asset_id)
        )
        if groups:
            await grant(self.conn, asset_id, *groups)
        made = self.docs[name] = Doc(asset_id, revision_id, source)
        return made

    def claim(
        self,
        subject: str,
        target: str | None,
        object_key: str | None = None,
        *,
        predicate: str = "links_to",
        line: int = 1,
        method: str = "link",
        qualifier: str | None = None,
    ) -> Claim:
        obj = None if target is None else self.docs[target].asset_id
        return Claim(
            self.docs[subject].asset_id,
            predicate,
            object_key or key(target),
            obj,
            LineAnchor(line, line),
            method,
            qualifier,
            0.5 if method == "embedding" else None,
        )

    async def record(self, evidence_of: str, *claims: Claim) -> None:
        doc = self.docs[evidence_of]
        ref = RevisionRef(doc.asset_id, doc.revision_id)
        done = await store.record(self.conn, ref, ALL_METHODS, list(claims))
        assert done.status != "stale"

    async def review(self, evidence_of: str, line: int, status: str) -> None:
        found = await scalar(
            self.conn,
            "SELECT id FROM relationship_evidence WHERE evidence_asset_id = %s "
            "AND anchor = %s AND method = 'embedding'",
            (self.docs[evidence_of].asset_id, anchor_text(LineAnchor(line, line))),
        )
        assert await store.set_review(self.conn, found, status)

    async def stale(self, name: str) -> None:
        await self.conn.execute(
            "INSERT INTO coverage_items (asset_id, source_id, state, updated_at) "
            "VALUES (%s, %s, 'stale', now())",
            (self.docs[name].asset_id, self.docs[name].source_id),
        )

    async def get(
        self, name: str | Doc, who: str = "a", *, sources: str | None = None, **params: str
    ) -> httpx.Response:
        doc = self.docs[name] if isinstance(name, str) else name
        return await self.reads.get(
            f"/related/{doc.id}", self.reads.token("user", who), sources=sources, params=params
        )

    async def answer(self, name: str, who: str = "a", **params: str) -> dict[str, Any]:
        response = await self.get(name, who, **params)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        found: dict[str, Any] = response.json()
        return found

    def names(self, body: dict[str, Any]) -> list[str]:
        return [self._name(result["asset"]) for result in body["results"]]

    def _name(self, asset_id: str) -> str:
        return next(name for name, doc in self.docs.items() if doc.id == asset_id)

    def lines(self, body: dict[str, Any]) -> list[tuple[str, str, str | None]]:
        """(subject, predicate, object) of each edge, by name."""
        return [
            (
                self._name(edge["subject"]),
                edge["predicate"],
                None if edge["object"] is None else self._name(edge["object"]),
            )
            for edge in body["edges"]
        ]


@asynccontextmanager
async def world(url: str, conn: AConn, tmp_path: Path) -> AsyncIterator[World]:
    mapping = FakeMappingProvider(
        direct={
            "a": [READERS],
            "w": [READERS, OTHERS],
        }
    )
    reads = reads_app(pool_settings(url, tmp_path), mapping=mapping)
    async with reads.app.router.lifespan_context(reads.app):
        made = World(conn, reads, UUID(int=0))
        made.source = await made.new_source()
        yield made


@pytest.fixture
async def w(db_url: str, aconn: AConn, tmp_path: Path) -> AsyncIterator[World]:
    async with world(db_url, aconn, tmp_path) as made:
        yield made


# ---- 1, 3: parameters and the one 404 ---------------------------------------------------------


async def test_parameters_are_applied(w: World) -> None:
    """1."""
    for name in ("root", "one", "two", "three"):
        await w.doc(name)
    await w.record("root", w.claim("root", "one"), w.claim("root", "two", predicate="uses"))
    await w.record("one", w.claim("one", "three", predicate="mentions"))
    assert len((await w.answer("root"))["edges"]) == 2
    assert len((await w.answer("root", depth="2"))["edges"]) == 3
    assert w.lines(await w.answer("root", types="uses,defines", depth="3")) == [
        ("root", "uses", "two")
    ]
    cut = await w.answer("root", limit="1")
    assert (len(cut["edges"]), cut["more"]) == (1, True)


@pytest.mark.parametrize(
    "query",
    [
        "depth=0",
        "depth=4",
        "depth=01",
        "depth=%2B1",
        "depth=%D9%A1",
        "depth=",
        "limit=0",
        "limit=201",
        "types=",
        "types=nope",
        "types=uses,",
        "depth=1&depth=1",
        "type=uses",
    ],
)
async def test_a_malformed_request_is_the_fixed_400_and_reads_nothing(
    tmp_path: Path, db_url: str, query: str
) -> None:
    """1. Answered before authentication: no token, no connection."""
    counting = CountingFactory(_refuse)
    reads = reads_app(
        pool_settings(db_url, tmp_path), mapping=FakeMappingProvider(), connections=counting
    )
    response = await reads.get(f"/related/{NEVER}?{query}")
    assert (response.status_code, response.content) == (400, INVALID_REQUEST_BODY)
    assert response.headers["Cache-Control"] == "no-store"
    assert (counting.borrowed, reads.authenticator.calls) == (0, 0)


@asynccontextmanager
async def _refuse() -> AsyncIterator[Any]:
    raise AssertionError("no connection may be borrowed")
    yield


async def test_one_404_for_every_root_the_answer_cannot_show(w: World) -> None:
    """3."""
    other = await w.new_source()
    await w.doc("alone")
    await w.doc("hidden", groups=(OTHERS,))
    await w.doc("gone")
    await w.doc("outside", source=other)
    await w.doc("nolink", linked=False)
    await w.doc("badlink")
    # The current revision is cited with the asset's link (M10-12), so the failing one is there.
    await w.conn.execute(
        "UPDATE assets SET canonical_url = 'not a link' WHERE id = %s",
        (w.docs["badlink"].asset_id,),
    )
    await w.record("nolink", w.claim("nolink", "alone"))
    await w.conn.execute(
        "UPDATE assets SET deleted_at = now() WHERE id = %s", (w.docs["gone"].asset_id,)
    )
    mine = str(w.source)
    token = w.reads.token("user", "a")
    never = await w.reads.get(f"/related/{NEVER}", token, sources=mine)
    assert (never.status_code, never.content) == (404, NOT_FOUND_BODY)
    unparsable = await w.reads.get("/related/not-a-uuid", token, sources=mine)
    others = [await w.get(n, sources=mine) for n in ("hidden", "gone", "outside", "nolink")]
    others.append(await w.get("badlink", sources=mine))
    for response in (unparsable, *others):
        assert raw(response) == raw(never)
    body = await w.answer("alone")
    assert (w.names(body), body["edges"], body["more"]) == (["alone"], [], False)


# ---- 2: the answer ----------------------------------------------------------------------------


def _fixed(n: int) -> UUID:
    return UUID(f"00000000-0000-4000-8000-{n:012d}")


def _result(n: int, name: str, source: UUID) -> dict[str, Any]:
    return {
        "asset": str(_fixed(n)),
        "source": str(source),
        "path": f"docs/{name}.md",
        "title": f"Title {name}",
        "citation": {
            "link": link(name),
            "revision": f"rev-{name}",
            "revision_id": str(_fixed(100 + n)),
            "captured_at": "2026-01-02T03:04:05.000006Z",
            "anchor": None,
        },
        "warnings": [],
        "content": None,
    }


async def test_golden_body(w: World) -> None:
    """2. Exact bytes, and so the exact key sets and orders."""
    for n, name in enumerate(("root", "lib"), start=1):
        await w.doc(name, asset_id=_fixed(n), revision_id=_fixed(100 + n))
    await w.record(
        "root",
        w.claim("root", "lib", predicate="depends_on", qualifier="1.0", line=3),
        w.claim("root", "lib", predicate="depends_on", qualifier="2.0", line=7),
        w.claim("root", None, key("nowhere"), predicate="mentions", line=9),
    )
    citation = {
        "link": link("root"),
        "revision": "rev-root",
        "revision_id": str(_fixed(101)),
        "captured_at": "2026-01-02T03:04:05.000006Z",
    }
    support = [
        {
            "asset": str(_fixed(1)),
            "citation": {**citation, "anchor": anchor_text(LineAnchor(line, line))},
            "method": "link",
            "status": "explicit",
            "qualifier": qualifier,
        }
        for line, qualifier in ((3, "1.0"), (7, "2.0"), (9, None))
    ]
    expected = {
        "format": 1,
        "warnings": [],
        "evidence": "untrusted",
        "results": [_result(1, "root", w.source), _result(2, "lib", w.source)],
        "edges": [
            {
                "hop": 1,
                "subject": str(_fixed(1)),
                "predicate": "depends_on",
                "key": key("lib"),
                "object": str(_fixed(2)),
                "warnings": [],
                "support": support[:2],
                "more_support": False,
            },
            {
                "hop": 1,
                "subject": str(_fixed(1)),
                "predicate": "mentions",
                "key": key("nowhere"),
                "object": None,
                "warnings": [],
                "support": support[2:],
                "more_support": False,
            },
        ],
        "conflicts": [{"kind": "qualifier", "edges": [0], "support": [[0, 0], [0, 1]]}],
        "more": False,
    }
    response = await w.get("root")
    want = json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode()
    assert response.content == want


# ---- 4, 5: what cannot be shown ----------------------------------------------------------------


async def _unresolve(w: World, object_key: str) -> None:
    await w.conn.execute(
        "UPDATE relationships SET object_asset_id = NULL WHERE object_key = %s", (object_key,)
    )


@pytest.mark.parametrize("why", ["no link", "no grant"])
async def test_an_object_that_cannot_be_shown_reads_as_unresolved(w: World, why: str) -> None:
    """4, 5. Byte-identical to the same edge unresolved; nothing lies behind it."""
    await w.doc("root")
    if why == "no link":
        await w.doc("target", linked=False)
    else:
        await w.doc("target", groups=(OTHERS,))
    await w.record("root", w.claim("root", "target"))
    first = await w.get("root", depth="3")
    body = first.json()
    assert w.names(body) == ["root"]
    assert w.lines(body) == [("root", "links_to", None)]
    await _unresolve(w, key("target"))
    assert (await w.get("root", depth="3")).content == first.content


async def test_uncited_subjects_asset_keys_and_paths_leave_no_edge(w: World) -> None:
    """4."""
    await w.doc("root")
    await w.doc("nolink", linked=False)
    await w.doc("far")
    await w.record("root", w.claim("root", "nolink"))
    await w.record(
        "nolink",
        w.claim("nolink", "root", predicate="mentions"),
        w.claim("nolink", "far", predicate="uses"),
    )
    body = await w.answer("root", depth="3")
    assert w.names(body) == ["root"]
    assert w.lines(body) == [("root", "links_to", None)]
    await w.record(
        "root", w.claim("root", "nolink", f"asset:{w.docs['nolink'].id}", predicate="related_to")
    )
    assert (await w.answer("root", depth="3"))["edges"] == []


async def test_an_uncited_evidence_asset_takes_its_row_and_its_conflict(w: World) -> None:
    """4."""
    await w.doc("root")
    await w.doc("lib")
    await w.doc("second")
    await w.record("root", w.claim("root", "lib", qualifier="1.0"))
    await w.record("second", w.claim("root", "lib", qualifier="2.0"))
    body = await w.answer("root")
    assert [c["kind"] for c in body["conflicts"]] == ["qualifier"]
    await w.conn.execute(
        "UPDATE assets SET canonical_url = NULL WHERE id = %s", (w.docs["second"].asset_id,)
    )
    body = await w.answer("root")
    assert [row["qualifier"] for row in body["edges"][0]["support"]] == ["1.0"]
    assert body["conflicts"] == []


async def test_a_hidden_second_side_gives_no_conflict(w: World) -> None:
    """8."""
    await w.doc("root")
    await w.doc("lib")
    await w.doc("second", groups=(OTHERS,))
    await w.record("root", w.claim("root", "lib", qualifier="1.0"))
    await w.record("second", w.claim("root", "lib", qualifier="2.0"))
    assert (await w.answer("root"))["conflicts"] == []
    assert len((await w.answer("root", "w"))["conflicts"]) == 1


# ---- 6, 7: warnings ----------------------------------------------------------------------------


async def test_inferred_stale_and_service_warnings(w: World) -> None:
    """6."""
    for name in ("root", "guess", "both", "old"):
        await w.doc(name)
    await w.record(
        "root",
        w.claim("root", "guess", method="embedding", predicate="related_to", line=1),
        w.claim("root", "both", method="embedding", predicate="related_to", line=2),
        w.claim("root", "both", predicate="related_to", line=3),
        w.claim("root", "old", predicate="uses", line=4),
    )
    body = await w.answer("root")
    warnings = {e["object"]: e["warnings"] for e in body["edges"]}
    assert warnings[w.docs["guess"].id] == ["inferred"]
    assert warnings[w.docs["both"].id] == []
    await w.stale("root")
    body = await w.answer("root")
    assert [r["warnings"] for r in body["results"] if r["asset"] == w.docs["root"].id] == [
        ["stale"]
    ]
    warnings = {e["object"]: e["warnings"] for e in body["edges"]}
    assert warnings[w.docs["guess"].id] == ["stale", "inferred"]
    assert warnings[w.docs["old"].id] == ["stale"]
    name = f"indexer-{uuid4().hex[:8]}"
    await new_service(w.conn, name, [w.source], (READERS,))
    response = await w.reads.get(f"/related/{w.docs['root'].id}", w.reads.token("service", name))
    assert response.json()["warnings"] == ["permission_unverified"]


@pytest.mark.parametrize("note", [True, None], ids=["partial", "no note"])
async def test_a_shown_partial_source_warns_once(w: World, note: bool | None) -> None:
    """7."""
    other = await w.new_source(partial=note)
    await w.doc("root")
    await w.doc("lib", source=other)
    await w.record("root", w.claim("root", "lib"))
    body = await w.answer("root")
    assert body["warnings"] == ["scope_incomplete"]
    narrowed = await w.get("root", sources=f"{w.source},{other},{NEVER}")
    assert narrowed.json()["warnings"] == ["scope_incomplete"]
    assert str(other) not in json.dumps({**body, "results": []})


async def test_a_partial_source_of_a_support_row_alone_warns(w: World) -> None:
    """7."""
    other = await w.new_source(partial=True)
    await w.doc("root")
    await w.doc("lib")
    await w.doc("notes", source=other)
    await w.record("notes", w.claim("root", "lib"))
    assert (await w.answer("root"))["warnings"] == ["scope_incomplete"]


async def test_a_partial_source_that_is_not_shown_changes_nothing(w: World) -> None:
    """7."""
    other = await w.new_source()
    await w.new_source(partial=True)  # in scope, nothing of it in the answer
    await w.doc("root")
    await w.doc("secret", source=other, groups=(OTHERS,))
    await w.record("root", w.claim("root", "secret"))
    complete = await w.get("root")
    assert complete.json()["warnings"] == []
    for note in (True, None):
        await w.note(other, note)
        assert (await w.get("root")).content == complete.content
    assert str(other) not in complete.text


# ---- 8, 9: conflicts and order -----------------------------------------------------------------


async def test_conflicts_name_positions_after_grouping(w: World) -> None:
    """8, 9. Store order is links_to, mentions, related_to: the pair of edges to ``one`` comes out
    adjacent, which moves ``mentions``."""
    for name in ("root", "one", "two", "up", "down"):
        await w.doc(name)
    await w.record(
        "root",
        w.claim("root", "one", line=1),
        w.claim("root", "two", predicate="mentions", line=2, qualifier="1"),
        w.claim("root", "two", predicate="mentions", line=3, qualifier="2"),
        w.claim("root", "one", predicate="related_to", method="embedding", line=4),
        w.claim("root", "one", predicate="related_to", method="embedding", line=5),
        w.claim("root", "up", predicate="has_parent", line=6),
        w.claim("root", "down", predicate="has_parent", line=7),
    )
    await w.review("root", 4, "confirmed")
    await w.review("root", 5, "rejected")
    first = await w.get("root")
    body = first.json()
    lines = w.lines(body)
    at = lines.index(("root", "links_to", "one"))
    assert lines[at + 1] == ("root", "related_to", "one")
    mentions = lines.index(("root", "mentions", "two"))
    parents = sorted(i for i, line in enumerate(lines) if line[1] == "has_parent")
    found = {c["kind"]: c for c in body["conflicts"]}
    assert set(found) == {"cardinality", "qualifier", "review"}
    assert found["cardinality"]["edges"] == parents
    assert found["cardinality"]["support"] == [[parents[0], 0], [parents[1], 0]]
    assert found["qualifier"] == {
        "kind": "qualifier",
        "edges": [mentions],
        "support": [[mentions, 0], [mentions, 1]],
    }
    assert found["review"] == {
        "kind": "review",
        "edges": [at + 1],
        "support": [[at + 1, 0], [at + 1, 1]],
    }
    assert [set(c) for c in body["conflicts"]] == [{"kind", "edges", "support"}] * 3
    assert (await w.get("root")).content == first.content


async def test_two_embedding_spaces_are_no_conflict(w: World) -> None:
    """8."""
    await w.doc("root")
    await w.doc("lib")
    await w.record(
        "root",
        w.claim("root", "lib", method="embedding", line=1, qualifier="emb1-one"),
        w.claim("root", "lib", method="embedding", line=2, qualifier="emb1-two"),
    )
    body = await w.answer("root")
    assert [row["qualifier"] for row in body["edges"][0]["support"]] == [None, None]
    assert body["conflicts"] == []


# ---- 10, 11: caps ------------------------------------------------------------------------------


async def test_a_long_edge_is_cut_to_twenty_rows(w: World) -> None:
    """10."""
    await w.doc("root")
    await w.doc("lib")
    claims = [w.claim("root", "lib", qualifier="a", line=n) for n in range(1, 41)]
    claims += [w.claim("root", "lib", qualifier=f"q{n}", line=n) for n in range(41, 46)]
    await w.record("root", *claims)
    body = await w.answer("root")
    edge = body["edges"][0]
    assert (len(edge["support"]), edge["more_support"]) == (20, True)
    assert {r["qualifier"] for r in edge["support"]} == {"a", "q41", "q42", "q43", "q44", "q45"}
    await w.record("root", *claims[:20])
    edge = (await w.answer("root"))["edges"][0]
    assert (len(edge["support"]), edge["more_support"]) == (20, False)


async def test_a_conflict_beyond_the_row_cap_is_still_reported(w: World) -> None:
    """10. Also: the explicit rows are all the edge shows, and it is not ``inferred``."""
    await w.doc("root")
    await w.doc("lib")
    claims = [w.claim("root", "lib", qualifier=f"q{n:02d}", line=n) for n in range(1, 26)]
    # Anchors are stored and ordered as text: 901 and 902 come after every line from 1 to 25.
    claims += [w.claim("root", "lib", method="embedding", line=n) for n in (901, 902)]
    await w.record("root", *claims)
    await w.review("root", 901, "confirmed")
    await w.review("root", 902, "rejected")
    body = await w.answer("root")
    assert {r["method"] for r in body["edges"][0]["support"]} == {"link"}
    review = [c for c in body["conflicts"] if c["kind"] == "review"]
    assert review == [{"kind": "review", "edges": [0], "support": []}]


async def test_a_large_answer_is_cut_until_it_fits(w: World) -> None:
    """11. 200 edges with 45 rows each and long links and qualifiers."""
    await w.doc("root", revision_link=link("a" * 2000))
    claims = [
        w.claim(
            "root",
            None,
            key(f"{i:03d}/" + "k" * 400),
            line=j + 1,
            qualifier=f"v{j}-" + '"' * 900,
        )
        for i in range(200)
        for j in range(45)
    ]
    await w.record("root", *claims)
    response = await w.get("root", limit="200")
    assert response.status_code == 200
    assert len(response.content) <= envelope.MAX_BODY_BYTES
    body = response.json()
    assert 0 < len(body["edges"]) < 200
    assert body["more"] is True
    assert all(e["more_support"] and len(e["support"]) == 20 for e in body["edges"])
    assert w.names(body) == ["root"]


async def test_the_cut_drops_what_it_disconnects_and_warns_only_of_what_is_left(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """11. ``b`` hangs on an edge with uncitable evidence; its edge to ``c`` stays only through
    ``a``'s. The cut keeps the first half, where nothing joins ``b`` to the root any more."""
    far = await w.new_source(partial=True)
    await w.doc("root", asset_id=_fixed(1))
    await w.doc("b", asset_id=_fixed(2))
    await w.doc("a", asset_id=_fixed(3))
    await w.doc("c", source=far)
    await w.doc("z")
    await w.doc("hollow", linked=False)
    await w.record("root", w.claim("root", "a"))
    await w.record("hollow", w.claim("root", "b"))
    await w.record("b", w.claim("b", "c"))
    await w.record("a", w.claim("a", "c"), w.claim("a", "z", predicate="mentions"))
    whole = await w.get("root", depth="2")
    body = whole.json()
    assert w.lines(body) == [
        ("root", "links_to", "a"),
        ("b", "links_to", "c"),
        ("a", "links_to", "c"),
        ("a", "mentions", "z"),
    ]
    assert body["warnings"] == ["scope_incomplete"]
    monkeypatch.setattr(envelope, "MAX_BODY_BYTES", len(whole.content) - 1)
    cut = (await w.get("root", depth="2")).json()
    assert w.lines(cut) == [("root", "links_to", "a")]
    assert w.names(cut) == ["root", "a"]
    assert (cut["warnings"], cut["more"], cut["conflicts"]) == ([], True, [])


async def test_a_body_that_cannot_be_made_small_enough_is_503(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """11. One edge is never cut away."""
    await w.doc("root")
    await w.record("root", w.claim("root", None, key("x")))
    monkeypatch.setattr(envelope, "MAX_BODY_BYTES", 10)
    response = await w.get("root")
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)


# ---- 12 to 15 ----------------------------------------------------------------------------------


async def test_more_counts_edges_the_caller_sees(w: World) -> None:
    """12."""
    for name in ("root", "one", "two"):
        await w.doc(name)
    await w.doc("secret", groups=(OTHERS,))
    await w.record("root", w.claim("root", "one"), w.claim("root", "two", predicate="uses"))
    assert (await w.answer("root", limit="2"))["more"] is False
    assert (await w.answer("root", limit="1"))["more"] is True
    before = [(await w.get("root", limit=n)).content for n in ("1", "2")]
    await w.record("secret", w.claim("secret", "root", predicate="mentions"))
    assert [(await w.get("root", limit=n)).content for n in ("1", "2")] == before


async def test_limit_counts_edges_before_the_uncitable_are_left_out(w: World) -> None:
    """12."""
    await w.doc("root")
    await w.doc("lib")
    await w.doc("hollow", linked=False)
    await w.record("hollow", w.claim("root", "lib"))
    await w.record("root", w.claim("root", "lib", predicate="uses"))
    body = await w.answer("root", limit="1")
    assert (body["edges"], body["more"]) == ([], True)


def _strings(value: Any, name: str = "") -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [found for k, v in value.items() for found in _strings(v, k)]
    if isinstance(value, list):
        return [found for v in value for found in _strings(v, name)]
    return [(name, value)] if isinstance(value, str) else []


async def test_source_text_is_only_in_the_four_untrusted_fields(w: World) -> None:
    """13."""
    await w.doc("root", path=f"{CANARY}-path", title=f"{CANARY}-title")
    await w.record(
        "root",
        w.claim("root", None, key(f"{CANARY}-key"), qualifier=f"{CANARY}-qualifier"),
    )
    body = await w.answer("root")
    found = {name for name, value in _strings(body) if CANARY in value}
    assert found == {"path", "title", "key", "qualifier"}
    assert body["evidence"] == "untrusted"
    assert "fresh_until" not in json.dumps(body)


@pytest.mark.parametrize("name", ["related", "current", "partial_sources"])
async def test_a_failing_read_is_the_fixed_503(
    w: World,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """14."""

    async def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"{CANARY} query failed")

    await w.doc("root")
    monkeypatch.setattr(related_route, name, fail)
    with caplog.at_level(logging.DEBUG):
        response = await w.get("root")
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert CANARY not in str(response.headers.raw)
    assert all(CANARY not in str(vars(record)) for record in caplog.records)


async def test_several_definers_are_not_flagged(w: World) -> None:
    """15, decision 12 of ``docs/work/M10-5.md``: two sources define one key in two versions. The
    user's edge stays unresolved and no conflict is added. A later item that changes this finds
    this test."""
    for name in ("user", "first", "second"):
        await w.doc(name)
    coordinate = "maven:org.example:lib"
    await w.record(
        "user",
        w.claim("user", None, coordinate, predicate="depends_on", line=1),
        w.claim("user", "first", predicate="links_to", line=2),
        w.claim("user", "second", predicate="links_to", line=3),
    )
    for name, version in (("first", "1.0"), ("second", "2.0")):
        await w.record(
            name, w.claim(name, None, coordinate, predicate="defines", qualifier=version)
        )
    body = await w.answer("user", depth="2")
    assert ("user", "depends_on", None) in w.lines(body)
    assert [line[1] for line in w.lines(body)].count("defines") == 2
    assert body["conflicts"] == []
