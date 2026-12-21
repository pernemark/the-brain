"""M09-11 criterion 2: the case matrix at every hop, through the differential oracle.

Real PostgreSQL and real permission evidence; SYNTHETIC graphs (``cases.py``). Every ``related``
call here goes through a spy on ``store_reads.edges`` that checks each returned evidence row is at
its asset's current ``fetched`` revision (criterion 3, over the whole matrix), and every log record
of every logger is captured at ``DEBUG`` and searched for the case's canaries and hidden ids
(criterion 10).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets
from brain.permissions.scope_policy import EffectiveScope, Entitlement, intersect
from brain.relationships import store_reads
from brain.relationships.related_types import EMPTY, Related
from tests.relationships.leak.cases import GENERAL, ROLES, build_case, build_root_case, matrix
from tests.relationships.leak.graph_corpus import (
    EDITORS,
    INDEXER,
    SAM,
    full_text,
    leaks,
    public_view,
)
from tests.relationships.leak.oracle import differential
from tests.relationships.support import AConn, CountingConnection, serialise

pytestmark = pytest.mark.anyio
EMPTY_TEXT = serialise(EMPTY)


@pytest.fixture(autouse=True)
def current_evidence_pin(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Each row ``store_reads.edges`` returns is at its asset's current revision (criterion 3).

    ``traversal._Walk.check`` relies on this: it verifies each evidence asset at the row's own
    revision and checks an asset once per call."""
    real_edges, real_current = store_reads.edges, store_reads.current_revisions
    checked = [0]

    async def spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        read = await real_edges(conn, asset_ids, **kw)
        rows = [row for edge in read.edges for row in edge.evidence]
        current = await real_current(conn, sorted({row.evidence_asset_id for row in rows}))
        for row in rows:
            assert current.get(row.evidence_asset_id) == row.evidence_revision_id
        checked[0] += len(rows)
        return read

    monkeypatch.setattr(store_reads, "edges", spy)
    return checked


@pytest.fixture(autouse=True)
def every_log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG)
    for name in list(logging.root.manager.loggerDict):
        caplog.set_level(logging.DEBUG, logger=name)
    return caplog


def assert_logs_clean(
    caplog: pytest.LogCaptureFixture, canaries: list[str], ids: list[UUID]
) -> None:
    for record in caplog.records:
        text = f"{record.getMessage()} {record.args!r} {record.__dict__!r}"
        assert leaks(text, canaries, ids) == []


def cell_id(cell: tuple[str, str, int]) -> str:
    return f"{cell[0]}-{cell[1]}-hop{cell[2]}"


@pytest.mark.parametrize("cell", matrix(), ids=cell_id)
async def test_cell(
    aconn: AConn,
    cell: tuple[str, str, int],
    every_log: pytest.LogCaptureFixture,
    current_evidence_pin: list[int],
) -> None:
    role, condition, hop = cell
    case = await build_case(aconn, role, condition, hop)
    canaries = case.graph.part.all_canaries()

    async def named_service(out1: Related) -> None:
        # Amendment M02-10 1: the user (``s`` itself) and the service the connector named, each
        # in scope, see nothing of the part.
        scope = case.graph.scope(case.main, case.tsrc, subject=INDEXER)
        assert case.tsrc in scope.sources
        seen = await case.graph.call(case.root.asset_id, subject=INDEXER, scope=scope)
        assert leaks(full_text(seen), canaries, await case.graph.hidden_ids()) == []
        assert public_view(seen) == public_view(out1)

    outputs = await differential(case, while_on=named_service if condition == "platform" else None)
    assert len(outputs.out1.edges) >= 6  # the path and its siblings: never empty by accident
    beyond = [edge for edge in outputs.out1.edges if edge.hop > 3]
    assert beyond == []
    assert current_evidence_pin[0] > 0
    assert_logs_clean(every_log, canaries, await case.graph.hidden_ids())


# ---- scope intersection narrower in principals (hop 2) ----------------------------------------


@pytest.mark.parametrize("role", ROLES[:-1])
async def test_scope_narrower_in_principals_gives_empty(aconn: AConn, role: str) -> None:
    case = await build_case(aconn, role, "scope_principals", 2)
    sources = frozenset({case.main, case.tsrc})
    control = await case.graph.call(case.root.asset_id, scope=case.scope_off)
    shown, _ = case.graph.part.shown_by_control(3)
    assert all(text in full_text(control) for text in shown)  # T is granted only to EDITORS
    narrower = Entitlement(
        sources, SAM.principals - {p for p in SAM.principals if p.value == EDITORS}
    )
    scope = intersect(None, narrower)
    counting = CountingConnection(aconn)
    result = await case.graph.call(case.root.asset_id, scope=scope, conn=cast(AConn, counting))
    assert serialise(result) == EMPTY_TEXT
    assert counting.statements == 0


# ---- the root -------------------------------------------------------------------------------


@pytest.mark.parametrize("condition", [*GENERAL, "scope_sources"])
async def test_a_hidden_root_gives_empty(aconn: AConn, condition: str) -> None:
    case = await build_root_case(aconn, condition)
    control = await case.graph.call(case.root.asset_id, scope=case.scope_off)
    assert len(control.edges) == 2
    await case.switch_on()
    result = await case.graph.call(case.root.asset_id, scope=case.scope_on)
    assert result == EMPTY
    assert serialise(result) == EMPTY_TEXT


async def test_a_tombstone_a_new_id_and_a_refused_pair_give_empty(aconn: AConn) -> None:
    case = await build_root_case(aconn, "unknown")
    gone = await assets.apply_change(
        aconn,
        assets.Change(case.main, f"synthetic-{uuid4()}", "deleted", f"k-{uuid4()}", "gone.md"),
    )
    assert gone.asset_id is not None
    for root in (gone.asset_id, uuid4()):
        assert serialise(await case.graph.call(root)) == EMPTY_TEXT
    refused = EffectiveScope(frozenset(case.graph.sources), frozenset(), narrowed=False)
    counting = CountingConnection(aconn)
    result = await case.graph.call(case.root.asset_id, scope=refused, conn=cast(AConn, counting))
    assert serialise(result) == EMPTY_TEXT
    assert counting.statements == 0
    assert len((await case.graph.call(case.root.asset_id)).edges) == 2
