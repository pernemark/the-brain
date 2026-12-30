"""M09-11 criterion 10: errors, ``repr`` and a failing store read show nothing hidden.

SYNTHETIC graphs. Every call of the matrix (``test_matrix.py``) and of the count cases
(``test_counts_and_paging.py``) runs with and without the hidden part without raising, so the run
with hidden data raises exactly when the run without it raises (never). Log records of every
matrix run are searched in ``test_matrix.py``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from brain.relationships import traversal
from tests.relationships.leak.cases import build_case
from tests.relationships.leak.graph_corpus import FRESHNESS, SAM, full_text, leaks, public_view
from tests.relationships.support import AConn

pytestmark = pytest.mark.anyio
UUIDS = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DEPTH = "depth must be an integer from 1 to 3"
LIMIT = "limit must be an integer from 1 to 1000"
PREDICATES = "predicates must be None or a frozenset of known predicates"


@pytest.mark.parametrize(
    ("field", "value", "text"),
    [
        ("depth", 0, DEPTH),
        ("depth", 4, DEPTH),
        ("depth", "RelLeakQZ-depth-QZend", DEPTH),
        ("depth", True, DEPTH),
        ("limit", 0, LIMIT),
        ("limit", 1001, LIMIT),
        ("limit", "RelLeakQZ-limit-QZend", LIMIT),
        ("predicates", frozenset({"RelLeakQZ-predicate-QZend"}), PREDICATES),
        ("predicates", {"links_to"}, PREDICATES),
    ],
)
async def test_argument_errors_are_fixed_text(
    aconn: AConn, field: str, value: Any, text: str
) -> None:
    case = await build_case(aconn, "in_subject", "revoked", 1)
    arguments: dict[str, Any] = {"depth": 1, "limit": 10, "predicates": None, field: value}
    with pytest.raises(ValueError, match=f"^{re.escape(text)}$") as raised:
        await traversal.related(
            aconn, SAM, case.graph.scope(), case.root.asset_id, freshness=FRESHNESS, **arguments
        )
    assert str(raised.value) == text
    assert raised.value.args == (text,)
    given = (
        [value] if isinstance(value, str) else list(value) if isinstance(value, frozenset) else []
    )
    assert [item for item in given if str(item) in text] == []


async def test_every_repr_is_fixed_or_a_visible_asset(aconn: AConn) -> None:
    case = await build_case(aconn, "evidence_one_of_two", "revoked", 1)
    control = await case.graph.call(case.root.asset_id)
    assert {c.kind for c in control.conflicts} == {"qualifier"}
    await case.switch_on()
    result = await case.graph.call(case.root.asset_id)
    for checked in (control, result):
        assert repr(checked) == "<Related>"
        assert all(repr(edge) == "<RelatedEdge>" for edge in checked.edges)
        assert all(repr(row) == "<RelatedEvidence>" for e in checked.edges for row in e.evidence)
        visible = {node.id: repr(node) for node in checked.nodes}
        visible |= {row.asset.id: repr(row.asset) for e in checked.edges for row in e.evidence}
        assert all(repr(node) == visible[node.id] for node in checked.nodes)
        # ``Conflict`` keeps the default dataclass ``repr`` (kind and ids). Its ids are those of
        # shown edges and shown rows only (criterion 5), so it holds nothing hidden.
        shown = {e.id for e in checked.edges} | {r.id for e in checked.edges for r in e.evidence}
        for conflict in checked.conflicts:
            assert {UUID(found) for found in UUIDS.findall(repr(conflict))} <= shown
    assert result.conflicts == ()
    hidden = await case.graph.hidden_ids()
    assert leaks(full_text(result), case.graph.part.all_canaries(), hidden) == []


class FailOnHopTwo:
    """The given connection, except that the second edge read runs a statement that fails."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.edge_reads = 0

    async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if "WITH picked AS" in text:
            self.edge_reads += 1
            if self.edge_reads == 2:
                return await self.inner.execute(b"SELECT 1 / 0")
        return await self.inner.execute(query, params, **options)


def chain(error: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or any(current is s for s in seen):
            continue
        seen.append(current)
        pending += [current.__cause__, current.__context__]
    return seen


@pytest.fixture
async def new_conn(migrated_database_url: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


async def test_a_store_failure_on_hop_two_propagates_without_hidden_data(
    aconn: AConn, new_conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    case = await build_case(aconn, "evidence_only_out", "revoked", 2)
    await case.switch_on()
    before = await case.graph.call(case.root.asset_id)
    failing = FailOnHopTwo(aconn)
    with pytest.raises(psycopg.errors.DivisionByZero) as raised:
        await case.graph.call(case.root.asset_id, conn=cast(AConn, failing))
    assert failing.edge_reads == 2
    canaries, hidden = case.graph.part.all_canaries(), await case.graph.hidden_ids()
    for error in chain(raised.value):
        text = f"{error!s} {error!r} {error.args!r}"
        assert leaks(text, canaries, hidden) == []
    assert leaks(caplog.text, canaries, hidden) == []
    after = await case.graph.call(case.root.asset_id, conn=new_conn)
    assert public_view(after) == public_view(before)
