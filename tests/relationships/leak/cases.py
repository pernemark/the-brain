"""The case matrix of criterion 2 (M09-11): one SYNTHETIC graph per role, condition and hop.

The root R is visible to ``s`` (``SAM``). A path R -> A -> B -> C covers hops 1 to 3, each hop
with a visible sibling (R -> S1, A -> S2, B -> S3), so no output is empty by accident. The hidden
part hangs off P, the hop-(h - 1) node of the path (R, A or B), and is hidden by one condition
applied to one target asset T in a source of its own:

- ``in_subject``: X -> P (``url:`` key), X = T. A visible Y -> X (``url:`` key) is the onward edge
  at hop h + 1: a frontier through the unverified X would show it (mutation 7).
- ``out_url_object``: P -> X (``url:`` key, shown unresolved), X = T, and Y -> X as above.
- ``out_asset_object``: P -> X (``asset:`` key), X = T, and Y -> X as above.
- ``evidence_only_out`` / ``evidence_only_in``: P -> V / V -> P whose only evidence is on H = T.
  V is visible, reached by no other edge, and has the onward edge V -> W (W reached by no other
  edge): a node list from every verified asset shows V (mutation 14), a frontier from verified
  candidate endpoints shows V -> W (mutation 15).
- ``evidence_one_of_two``: P -> Q with a row on P and a row on H = T.
- ``rejected_only``: P -> V whose one row (inferred method, on a visible E) is ``rejected``
  through ``store.set_review``; ``candidate`` (as built) is the condition off. V -> W as above.

Everything reached only through the hidden part (V, W, Y, E, their ids and edges) counts as hidden.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import pytest

from brain.core.catalog import evidence
from brain.core.catalog.errors import InvalidInput
from brain.permissions.scope_policy import EffectiveScope, Entitlement, intersect
from brain.relationships import store
from tests.relationships.leak.graph_corpus import (
    EDITORS,
    EMBEDDING,
    OTHERS,
    PLATFORM_PRINCIPALS,
    READERS,
    SAM,
    Graph,
    link,
    new_canary,
    url,
)
from tests.relationships.support import AConn, Doc, new_enabled_source, new_revision

ENDPOINT_ROLES = ("in_subject", "out_url_object", "out_asset_object")
EVIDENCE_ROLES = ("evidence_only_out", "evidence_only_in", "evidence_one_of_two")
ROLES = (*ENDPOINT_ROLES, *EVIDENCE_ROLES, "rejected_only")
# Conditions that hide the target asset T (the M03-4 harness's, applied to ``related``).
GENERAL = (
    "unknown",
    "error",
    "stale",
    "missing",
    "revoked",
    "disabled",
    "out_of_scope",
    "deleted",
    "failed",
    "skipped",
    "platform",
)
EVIDENCE_ONLY = ("older_revision",)  # only for a role whose T is an evidence asset
HOPS = (1, 2, 3)
_EVIDENCE_GRANTS = ("unknown", "error", "stale", "missing", "revoked", "platform")


def matrix() -> list[tuple[str, str, int]]:
    """Every (role, condition, hop) of criterion 2 that applies; ``LEFT_OUT`` lists the rest."""
    cells = [(role, c, hop) for role in ROLES[:-1] for c in GENERAL for hop in HOPS]
    cells += [(role, c, hop) for role in EVIDENCE_ROLES for c in EVIDENCE_ONLY for hop in HOPS]
    cells += [(role, "scope_sources", 2) for role in ROLES[:-1]]
    cells += [("rejected_only", "rejected", hop) for hop in HOPS]
    return cells


LEFT_OUT = (
    "older_revision for in_subject, out_url_object, out_asset_object (T is not an evidence asset)",
    "scope_sources at hop 1 and 3 (the work file places scope intersection at hop 2 only)",
    "every general condition for rejected_only (its condition is the review status)",
)


@dataclass
class Removal:
    sql: str
    params: tuple[object, ...]
    expected: int


class Case:
    """One cell: the graph built with the condition off, and the three switches of decision 2."""

    def __init__(self, graph: Graph, role: str, condition: str, hop: int) -> None:
        self.graph, self.role, self.condition, self.hop = graph, role, condition, hop
        self.main = self.tsrc = UUID(int=0)
        self.root = self.target = Doc(UUID(int=0), UUID(int=0))
        self.has_target = True
        self.stale_evidence: UUID | None = None
        self.review_row: UUID | None = None
        self.removals: list[Removal] = []
        self.extra: dict[str, Doc] = {}

    @property
    def scope_off(self) -> EffectiveScope:
        if self.condition == "scope_sources":
            both = frozenset({self.main, self.tsrc})
            return intersect(both, Entitlement(both, SAM.principals))
        return self.graph.scope(self.main, self.tsrc)

    @property
    def scope_on(self) -> EffectiveScope:
        if self.condition == "out_of_scope":
            return self.graph.scope(self.main)
        if self.condition == "scope_sources":
            entitled = Entitlement(frozenset({self.main}), SAM.principals)
            return intersect(frozenset({self.main, self.tsrc}), entitled)
        return self.scope_off

    async def grant_target(self) -> None:
        """T's permission evidence as built (the condition off)."""
        graph, asset = self.graph, self.target.asset_id
        if self.condition == "stale":
            stale = await evidence.record(graph.conn, asset, "known", [READERS], graph.stale_at())
            self.stale_evidence = stale.id
        principals = {"out_of_scope": ["public"], "scope_principals": [EDITORS]}
        given = principals.get(self.condition, [READERS])
        await evidence.record(graph.conn, asset, "known", given, graph.read_at())

    async def _sql(self, query: str, params: tuple[object, ...], expected: int) -> None:
        cursor = await self.graph.conn.execute(query.encode(), params)
        assert cursor.rowcount == expected

    async def switch_on(self) -> None:
        graph, asset, c = self.graph, self.target.asset_id, self.condition
        if c == "rejected":
            assert self.review_row is not None
            assert await store.set_review(graph.conn, self.review_row, "rejected")
        elif c in ("unknown", "error"):
            await evidence.record(graph.conn, asset, c, [], graph.read_at())
        elif c == "stale":
            query = "UPDATE assets SET current_evidence_id = %s WHERE id = %s"
            await self._sql(query, (self.stale_evidence, asset), 1)
        elif c == "missing":
            query = "UPDATE assets SET current_evidence_id = NULL WHERE id = %s"
            await self._sql(query, (asset,), 1)
        elif c == "revoked":
            await evidence.record(graph.conn, asset, "known", [OTHERS], graph.read_at())
        elif c == "platform":
            # The connector reports platform principals; the contract refuses them and the
            # engine records ``error`` evidence (amendment M02-10 1).
            with pytest.raises(InvalidInput):
                await evidence.record(
                    graph.conn, asset, "known", list(PLATFORM_PRINCIPALS), graph.read_at()
                )
            await evidence.record(graph.conn, asset, "error", [], graph.read_at())
        elif c == "disabled":
            await self._sql("UPDATE sources SET enabled = false WHERE id = %s", (self.tsrc,), 1)
        elif c == "deleted":
            await self._sql("UPDATE assets SET deleted_at = now() WHERE id = %s", (asset,), 1)
        elif c in ("failed", "skipped"):
            await new_revision(graph.conn, asset, status=c)
        elif c == "older_revision":
            await new_revision(graph.conn, asset)
        else:
            assert c in ("out_of_scope", "scope_sources"), c

    async def remove(self) -> None:
        """Step 3: take the hidden part out of the store, each statement's count exact."""
        assert self.removals
        for removal in self.removals:
            assert removal.expected > 0
            await self._sql(removal.sql, removal.params, removal.expected)

    async def switch_off(self) -> None:
        graph, asset, c = self.graph, self.target.asset_id, self.condition
        if c in _EVIDENCE_GRANTS:
            await evidence.record(graph.conn, asset, "known", [READERS], graph.read_at())
        elif c == "disabled":
            await self._sql("UPDATE sources SET enabled = true WHERE id = %s", (self.tsrc,), 1)
        elif c == "deleted":
            await self._sql("UPDATE assets SET deleted_at = NULL WHERE id = %s", (asset,), 1)
        elif c in ("failed", "skipped", "older_revision"):
            await new_revision(graph.conn, asset)
        else:  # scope conditions switch by scope; a rejected row was removed with its edge
            assert c in ("out_of_scope", "scope_sources", "rejected"), c

    def delete_rels(self, rels: list[UUID], rows: int) -> None:
        self.removals += [
            Removal(
                "DELETE FROM relationship_evidence WHERE relationship_id = ANY(%s)", (rels,), rows
            ),
            Removal("DELETE FROM relationships WHERE id = ANY(%s)", (rels,), len(rels)),
        ]


async def _base(graph: Graph, main: UUID) -> list[Doc]:
    """R, A, B, C and the siblings S1 to S3, all visible; returns [R, A, B]."""
    names = ("root", "a", "b", "c", "s1", "s2", "s3")
    docs = {name: await graph.doc(main, f"{name}-{main.hex[:8]}") for name in names}
    for parent, child, sibling in (("root", "a", "s1"), ("a", "b", "s2"), ("b", "c", "s3")):
        graph.say(docs[parent], link(docs[parent], url(f"base/{child}"), docs[child]))
        graph.say(docs[parent], link(docs[parent], url(f"base/{sibling}"), docs[sibling], n=2))
    return [docs["root"], docs["a"], docs["b"]]


async def build_case(conn: AConn, role: str, condition: str, hop: int) -> Case:
    """The graph of one cell, with the condition off (ctl1's state)."""
    graph = Graph(conn)
    case = Case(graph, role, condition, hop)
    case.main = await new_enabled_source(conn)
    case.tsrc = await new_enabled_source(conn)
    graph.sources = [case.main, case.tsrc]
    path = await _base(graph, case.main)
    case.root, parent = path[0], path[hop - 1]
    if role == "rejected_only":
        case.has_target = False
    else:
        case.target = await graph.doc(case.tsrc, "target", hidden_hop=hop, grant=None)
        await case.grant_target()
    await _HANG[_kind(role)](case, parent)
    await graph.flush()
    await _record_hidden(case, parent)
    return case


def _kind(role: str) -> str:
    return "endpoint" if role in ENDPOINT_ROLES else role


async def _hang_endpoint(case: Case, parent: Doc) -> None:
    graph, x, h = case.graph, case.target, case.hop
    y = await graph.doc(case.main, "y", hidden_hop=h + 1)
    case.extra = {"y": y}
    if case.role == "in_subject":
        graph.say(parent, link(x, url(_key(case, h)), parent, qualifier=_qual(case, h), n=3))
    elif case.role == "out_url_object":
        graph.say(parent, link(parent, url("visible/x"), x, n=3))
    else:
        key = f"asset:{x.asset_id}"
        graph.say(parent, link(parent, key, x, qualifier=_qual(case, h), n=3))
    graph.say(y, link(y, url(_key(case, h + 1)), x, qualifier=_qual(case, h + 1)))


async def _hang_far(case: Case, parent: Doc) -> None:
    """P -> V or V -> P with its evidence on H (or on E for ``rejected_only``), and V -> W."""
    graph, h = case.graph, case.hop
    v = await graph.doc(case.main, "v", hidden_hop=h)
    w = await graph.doc(case.main, "w", hidden_hop=h + 1)
    case.extra = {"v": v, "w": w}
    key, qualifier = url(_key(case, h)), _qual(case, h)
    if case.role == "rejected_only":
        e = await graph.doc(case.main, "e", hidden_hop=h)
        case.extra["e"] = e
        claim = link(parent, key, v, qualifier=qualifier, method="embedding")
        graph.say(e, claim, EMBEDDING)
    elif case.role == "evidence_only_in":
        graph.say(case.target, link(v, key, parent, qualifier=qualifier))
    else:
        graph.say(case.target, link(parent, key, v, qualifier=qualifier))
    graph.say(v, link(v, url(_key(case, h + 1)), w, qualifier=_qual(case, h + 1)))


async def _hang_two(case: Case, parent: Doc) -> None:
    graph = case.graph
    q = await graph.doc(case.main, "q")
    case.extra = {"q": q}
    graph.say(parent, link(parent, url("visible/q"), q, qualifier="1.0", n=4))
    graph.say(case.target, link(parent, url("visible/q"), q, qualifier=_qual(case, case.hop), n=7))


_HANG = {
    "endpoint": _hang_endpoint,
    "evidence_only_out": _hang_far,
    "evidence_only_in": _hang_far,
    "rejected_only": _hang_far,
    "evidence_one_of_two": _hang_two,
}


def _key(case: Case, hop: int) -> str:
    made = new_canary("key")
    case.graph.part.canaries.append((made, hop))
    return made


def _qual(case: Case, hop: int) -> str:
    made = new_canary("qual")
    case.graph.part.canaries.append((made, hop))
    return made


async def _hidden_rel(case: Case, subject: Doc, key: str, hop: int) -> UUID:
    rel = await case.graph.rel(subject, key)
    rows = await case.graph.rows(rel)
    assert len(rows) == 1
    case.graph.part.rels.append((rel, hop))
    case.graph.part.rows.append((rows[0], hop))
    return rel


async def _record_hidden(case: Case, parent: Doc) -> None:
    """Find the hidden relationships and rows by key, and plan their removal."""
    graph, h, role, extra = case.graph, case.hop, case.role, case.extra
    keys = {hop: value for value, hop in graph.part.canaries if value.startswith("RelLeakQZ-key")}
    if role in ENDPOINT_ROLES:
        y = extra["y"]
        onward = await _hidden_rel(case, y, url(keys[h + 1]), h + 1)
        if role == "in_subject":
            first = await _hidden_rel(case, case.target, url(keys[h]), h)
            case.delete_rels([first, onward], 2)
        elif role == "out_url_object":
            shown = await graph.rel(parent, url("visible/x"))
            case.removals.append(
                Removal(
                    "UPDATE relationships SET object_asset_id = NULL "
                    "WHERE id = %s AND object_asset_id = %s",
                    (shown, case.target.asset_id),
                    1,
                )
            )
            case.delete_rels([onward], 1)
        else:
            first = await _hidden_rel(case, parent, f"asset:{case.target.asset_id}", h)
            case.delete_rels([first, onward], 2)
    elif role == "evidence_one_of_two":
        rel = await graph.rel(parent, url("visible/q"))
        (row,) = await graph.rows(rel, case.target)
        graph.part.rows.append((row, h))
        query = "DELETE FROM relationship_evidence WHERE id = %s"
        case.removals.append(Removal(query, (row,), 1))
    else:
        v = extra["v"]
        subject = v if role == "evidence_only_in" else parent
        first = await _hidden_rel(case, subject, url(keys[h]), h)
        await _hidden_rel(case, v, url(keys[h + 1]), h + 1)  # V -> W stays (V is unreachable)
        if role == "rejected_only":
            (case.review_row,) = await graph.rows(first)
        case.delete_rels([first], 1)


async def build_root_case(conn: AConn, condition: str) -> Case:
    """R itself is the target, in a source of its own; R -> A -> B -> C as in every cell."""
    graph = Graph(conn)
    case = Case(graph, "root", condition, 0)
    case.main = await new_enabled_source(conn)
    case.tsrc = await new_enabled_source(conn)
    graph.sources = [case.main, case.tsrc]
    root = await graph.doc(case.tsrc, "root", hidden_hop=0, grant=None)
    case.root = case.target = root
    await case.grant_target()
    a, b = await graph.doc(case.main, "a"), await graph.doc(case.main, "b")
    graph.say(root, link(root, url("base/a"), a))
    graph.say(a, link(a, url("base/b"), b))
    await graph.flush()
    return case
