"""``brain.core.coverage.record`` and ``counts`` on real PostgreSQL (M02-6 criteria 2, 7 and 8,
amendments M01-9 1 and 2, M02-11 2). The engine paths are in ``tests/core/test_coverage.py``.
Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import coverage
from brain.core.catalog import assets, revisions, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.coverage import CoverageError
from brain.core.coverage_policy import Coverage, InvalidTransition, Step, observation_steps
from tests.core.catalog.conftest import AConn

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 1, 1, tzinfo=UTC)


async def new_asset(
    aconn: AConn, source_id: UUID, ext: str = "a", kind: str = "added", **fields: Any
) -> UUID:
    applied = await assets.apply_change(
        aconn, Change(source_id, ext, kind, f"{ext}-{kind}", path=f"docs/{ext}.md", **fields)
    )
    assert applied.asset_id is not None
    return applied.asset_id


async def row(aconn: AConn, asset_id: UUID) -> tuple[Any, ...] | None:
    cursor = await aconn.execute(
        "SELECT state, reason, collection_id, updated_at FROM coverage_items WHERE asset_id = %s",
        (asset_id,),
    )
    found = await cursor.fetchone()
    return None if found is None else tuple(found)


async def record(aconn: AConn, asset_id: UUID, steps: Any, now: datetime = T0) -> Coverage | None:
    async with aconn.transaction():
        return await coverage.record(aconn, asset_id, steps, now)


async def test_the_events_of_an_observation_become_one_row(aconn: AConn, source_id: UUID) -> None:
    created = await sources.upsert_collection(aconn, source_id, "repo", "Repo")
    asset_id = await new_asset(aconn, source_id, collection_id=created.id)
    result = await record(aconn, asset_id, observation_steps("added", "fetched"))
    assert result == Coverage("indexed", None)
    assert await row(aconn, asset_id) == ("indexed", None, created.id, T0)
    source = await (await aconn.execute("SELECT source_id FROM coverage_items")).fetchall()
    assert (source_id,) in [tuple(s) for s in source]


async def test_a_reason_is_stored_and_the_next_observation_replaces_it(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    await record(aconn, asset_id, observation_steps("added", "failed", "ConnectorError"))
    assert (await row(aconn, asset_id) or ())[:2] == ("failed", "ConnectorError")
    await record(aconn, asset_id, observation_steps("changed", "denied", "denied"))
    assert (await row(aconn, asset_id) or ())[:2] == ("denied", "denied")
    await record(aconn, asset_id, observation_steps("changed", "fetched"))
    assert (await row(aconn, asset_id) or ())[:2] == ("indexed", None)


async def test_updated_at_moves_only_when_the_state_or_the_reason_changes(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    steps = observation_steps("added", "fetched")
    await record(aconn, asset_id, steps, T0)
    await record(aconn, asset_id, steps, T0 + timedelta(hours=1))
    assert (await row(aconn, asset_id) or ())[3] == T0
    await record(
        aconn, asset_id, observation_steps("changed", "failed", "Boom"), T0 + timedelta(hours=2)
    )
    assert (await row(aconn, asset_id) or ())[3] == T0 + timedelta(hours=2)
    await record(
        aconn, asset_id, observation_steps("changed", "failed", "Other"), T0 + timedelta(hours=3)
    )
    assert (await row(aconn, asset_id) or ())[3] == T0 + timedelta(hours=3)  # a new reason


async def test_the_collection_is_copied_from_the_asset_each_time(
    aconn: AConn, source_id: UUID
) -> None:
    first = await sources.upsert_collection(aconn, source_id, "one", "One")
    second = await sources.upsert_collection(aconn, source_id, "two", "Two")
    asset_id = await new_asset(aconn, source_id, collection_id=first.id)
    await record(aconn, asset_id, observation_steps("added", "fetched"))
    assert (await row(aconn, asset_id) or ())[2] == first.id
    await assets.apply_change(
        aconn,
        Change(source_id, "a", "changed", "move", path="docs/a.md", collection_id=second.id),
    )
    await record(aconn, asset_id, observation_steps("changed", "fetched"))
    assert (await row(aconn, asset_id) or ())[2] == second.id


# --- deletion, tombstones, the ignored change (amendments M01-9 1 and 2) ------------------------


async def test_deleted_removes_the_row_and_is_a_no_op_without_one(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    await record(aconn, asset_id, observation_steps("added", "fetched"))
    await assets.apply_change(aconn, Change(source_id, "a", "deleted", "gone"))
    assert await record(aconn, asset_id, observation_steps("deleted", "")) is None
    assert await row(aconn, asset_id) is None
    assert await record(aconn, asset_id, observation_steps("deleted", "")) is None  # no row: no-op


async def test_a_tombstone_gets_no_row_and_the_deleted_event_is_a_no_op(
    aconn: AConn, source_id: UUID
) -> None:
    applied = await assets.apply_change(aconn, Change(source_id, "never", "deleted", "k", path="p"))
    assert applied.asset_id is not None
    assert await record(aconn, applied.asset_id, observation_steps("deleted", "")) is None
    assert await row(aconn, applied.asset_id) is None
    assert await coverage.counts(aconn, source_id) == []  # in no count


async def test_a_deleted_asset_gets_no_row_from_any_event_and_loses_a_stray_one(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    await record(aconn, asset_id, observation_steps("added", "fetched"))
    await assets.apply_change(aconn, Change(source_id, "a", "deleted", "gone"))
    await record(aconn, asset_id, [Step("failed", "Boom")])  # a failure record on a deleted asset
    assert await row(aconn, asset_id) is None


async def test_restored_enters_discovered_with_a_new_row_and_fetched_moves_it_on(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    await record(aconn, asset_id, observation_steps("added", "fetched"))
    await assets.apply_change(aconn, Change(source_id, "a", "deleted", "gone"))
    await record(aconn, asset_id, observation_steps("deleted", ""))
    restored = await assets.apply_change(
        aconn, Change(source_id, "a", "added", "back", path="docs/a.md")
    )
    assert restored.kind == "restored"
    await record(aconn, asset_id, [Step("restored")])
    assert (await row(aconn, asset_id) or ())[:2] == ("discovered", None)
    await record(aconn, asset_id, [Step("fetched")])
    assert (await row(aconn, asset_id) or ())[:2] == ("indexed", None)


async def test_no_steps_is_no_write(aconn: AConn, source_id: UUID) -> None:
    asset_id = await new_asset(aconn, source_id)
    assert await record(aconn, asset_id, observation_steps("ignored", "fetched")) is None
    assert await row(aconn, asset_id) is None


# --- the transaction (criterion 7, amendment M02-11 2) ------------------------------------------


async def test_the_recorder_refuses_a_connection_that_is_in_no_transaction(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    with pytest.raises(CoverageError, match="inside the transaction"):
        await coverage.record(aconn, asset_id, [Step("fetched")], T0)  # autocommit: no transaction
    assert await row(aconn, asset_id) is None


async def record_then_fail(aconn: AConn, asset_id: UUID, steps: Any) -> None:
    async with aconn.transaction():
        await coverage.record(aconn, asset_id, steps, T0)
        raise RuntimeError


async def test_a_rolled_back_transaction_takes_its_coverage_change_with_it(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    await record(aconn, asset_id, [Step("fetched")])
    with pytest.raises(RuntimeError):
        await record_then_fail(aconn, asset_id, [Step("failed", "Boom")])
    assert (await row(aconn, asset_id) or ())[:2] == ("indexed", None)
    with pytest.raises(RuntimeError):
        await record_then_fail(aconn, asset_id, [Step("deleted")])
    assert await row(aconn, asset_id) is not None  # a rolled-back delete leaves the row


async def test_a_bad_event_a_bad_reason_or_a_naive_time_writes_nothing(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await new_asset(aconn, source_id)
    with pytest.raises(InvalidTransition):
        await record(aconn, asset_id, [Step("ignored")])
    with pytest.raises(InvalidTransition):
        await record(aconn, asset_id, [Step("failed", "line one\x00")])
    with pytest.raises(CoverageError, match="timezone-aware"):
        await record(aconn, asset_id, [Step("fetched")], datetime(2026, 1, 1))
    assert await row(aconn, asset_id) is None


async def test_an_unknown_asset_is_refused(aconn: AConn) -> None:
    with pytest.raises(CoverageError, match="unknown asset"):
        await record(aconn, UUID(int=9), [Step("fetched")])


# --- counts (criterion 8) --------------------------------------------------------------------


async def test_counts_are_per_collection_with_the_null_group_and_a_total(
    aconn: AConn, source_id: UUID
) -> None:
    one = await sources.upsert_collection(aconn, source_id, "one", "One")
    plan = [("a", one.id, "fetched"), ("b", one.id, "denied"), ("c", None, "failed")]
    for ext, collection, outcome in plan:
        asset_id = await new_asset(aconn, source_id, ext, collection_id=collection)
        reason = None if outcome == "fetched" else outcome
        await record(aconn, asset_id, observation_steps("added", outcome, reason))
    found = {c.collection_id: c for c in await coverage.counts(aconn, source_id)}
    assert (found[one.id].indexed, found[one.id].denied, found[one.id].total) == (1, 1, 2)
    assert (found[None].failed, found[None].total, found[None].states_sum) == (1, 1, 1)


async def test_counts_are_documented_as_operator_only_and_unfiltered() -> None:
    doc = coverage.counts.__doc__ or ""
    assert "Operator-only" in doc
    assert "unfiltered" in doc
    assert "brain.permissions" in doc


async def test_counts_never_filter_by_permission(aconn: AConn, source_id: UUID) -> None:
    """An asset with no evidence at all (invisible to everyone) is counted: the counts are raw."""
    asset_id = await new_asset(aconn, source_id)
    await record(aconn, asset_id, observation_steps("added", "fetched"))
    [only] = await coverage.counts(aconn, source_id)
    assert (only.indexed, only.total) == (1, 1)
    cursor = await aconn.execute(
        "SELECT current_evidence_id FROM assets WHERE id = %s", (asset_id,)
    )
    assert (await cursor.fetchone() or (1,))[0] is None


async def test_a_database_that_refuses_a_row_raises_not_swallows(
    aconn: AConn, source_id: UUID
) -> None:
    """The recorder writes through the table's own checks: a bad row raises the driver's error."""
    asset_id = await new_asset(aconn, source_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        async with aconn.transaction():
            await aconn.execute(
                "INSERT INTO coverage_items (asset_id, source_id, state, updated_at) "
                "VALUES (%s, %s, 'failed', now())",
                (asset_id, source_id),
            )


# --- revisions.is_fetched (what tells a fetch that is behind the source) ----------------------


async def test_is_fetched_is_true_only_for_a_fetched_revision_of_that_asset(
    aconn: AConn, source_id: UUID
) -> None:
    good = RevisionInput("r1", content_hash="a" * 64)
    bad = RevisionInput("r2", crawl_status="failed", reason="Boom")
    await assets.apply_change(
        aconn, Change(source_id, "a", "added", "k1", path="docs/a.md", revision=good)
    )
    await assets.apply_change(
        aconn, Change(source_id, "a", "changed", "k2", path="docs/a.md", revision=bad)
    )
    await assets.apply_change(aconn, Change(source_id, "b", "added", "k3", path="docs/b.md"))
    assert await revisions.is_fetched(aconn, source_id, "a", "r1") is True
    assert await revisions.is_fetched(aconn, source_id, "a", "r2") is False  # failed
    assert await revisions.is_fetched(aconn, source_id, "a", "r9") is False  # unknown
    assert await revisions.is_fetched(aconn, source_id, "b", "r1") is False  # another asset


async def test_is_fetched_looks_only_at_the_asset_of_the_given_source(
    aconn: AConn, source_id: UUID
) -> None:
    """The same external id and revision in two sources: only the one holding it is true.
    Mutation: drop the ``a.source_id`` term from the query."""
    other = (await sources.upsert(aconn, name=f"other-{uuid4()}", connector_type="fake")).id
    good = RevisionInput("r1", content_hash="a" * 64)
    await assets.apply_change(
        aconn, Change(source_id, "a", "added", "k1", path="docs/a.md", revision=good)
    )
    await assets.apply_change(aconn, Change(other, "a", "added", "k2", path="docs/a.md"))
    assert await revisions.is_fetched(aconn, source_id, "a", "r1") is True
    assert await revisions.is_fetched(aconn, other, "a", "r1") is False
