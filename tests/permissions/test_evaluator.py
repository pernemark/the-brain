"""Decisions over the catalog on real PostgreSQL (M03-2 criteria 4 and 7; amendments M01-9 1, 2).

Every case of criterion 1 is built in the catalog through its write paths. For each, the
evaluator's single decision, its set-based answer and the pure rule applied to facts the test
reads itself must agree, and must equal the expected reason. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.permissions import evaluator, permission_policy
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Decision
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions.support import (
    FRESHNESS,
    change,
    grant,
    new_asset,
    new_source,
    raw_grant,
    read_facts,
    scope,
    set_enabled,
    user,
)

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
ALICE = user("alice", "github:team/x")


@dataclass
class World:
    conn: AConn
    home: UUID  # in scope
    other: UUID  # enabled, not in scope
    disabled: UUID  # in scope, disabled
    now: datetime


Setup = Callable[[World], Awaitable[UUID]]


async def _visible_held(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, ["github:team/x"])
    return asset


async def _visible_public(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, ["public"])
    return asset


async def _deleted_public(w: World) -> UUID:
    asset = await _visible_public(w)
    await change(w.conn, w.home, asset, "deleted")
    return asset


async def _tombstone(w: World) -> UUID:
    return await new_asset(w.conn, w.home, kind="deleted")


async def _restored_then_deleted(w: World) -> UUID:
    asset = await _deleted_public(w)
    await change(w.conn, w.home, asset, "added")
    await change(w.conn, w.home, asset, "deleted")
    return asset


async def _no_evidence(w: World) -> UUID:
    return await new_asset(w.conn, w.home)


async def _status(w: World, status: str) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, ["public"], read_at=w.now - timedelta(minutes=10))
    await grant(w.conn, asset, [], status=status)
    return asset


async def _unknown(w: World) -> UUID:
    return await _status(w, "unknown")


async def _error(w: World) -> UUID:
    return await _status(w, "error")


async def _malformed_stored(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await raw_grant(w.conn, asset, ["PUBLIC"])
    return asset


async def _stale(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, ["public"], read_at=w.now - timedelta(days=1, seconds=1))
    return asset


async def _out_of_scope(w: World) -> UUID:
    asset = await new_asset(w.conn, w.other)
    await grant(w.conn, asset, ["public"])
    return asset


async def _disabled_source(w: World) -> UUID:
    asset = await new_asset(w.conn, w.disabled)
    await grant(w.conn, asset, ["public"])
    return asset


async def _no_grant(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, ["github:team/y"])
    return asset


async def _known_empty(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, [])
    return asset


async def _older_grant_after_revocation(w: World) -> UUID:
    asset = await new_asset(w.conn, w.home)
    await grant(w.conn, asset, ["github:team/x"], read_at=w.now - timedelta(minutes=5))
    await grant(w.conn, asset, ["github:team/y"], read_at=w.now - timedelta(minutes=1))
    # A late report of the old grant: stored, never current, never read for a decision.
    await grant(w.conn, asset, ["github:team/x"], read_at=w.now - timedelta(minutes=3))
    return asset


CASES: list[tuple[str, Setup, str]] = [
    ("held principal", _visible_held, "visible"),
    ("public", _visible_public, "visible"),
    ("deleted with public evidence", _deleted_public, "deleted"),
    ("tombstone", _tombstone, "deleted"),
    ("restored then deleted", _restored_then_deleted, "deleted"),
    ("no evidence", _no_evidence, "no_evidence"),
    ("unknown after a public grant", _unknown, "evidence_unknown"),
    ("error after a public grant", _error, "evidence_unknown"),
    ("malformed stored principal", _malformed_stored, "evidence_unknown"),
    ("stale", _stale, "evidence_stale"),
    ("source outside scope", _out_of_scope, "out_of_scope"),
    ("disabled source in scope", _disabled_source, "out_of_scope"),
    ("no principal in common", _no_grant, "no_grant"),
    ("known, no principals", _known_empty, "no_grant"),
    ("older grant stored after a revocation", _older_grant_after_revocation, "no_grant"),
]


@pytest.fixture
async def world(aconn: AConn) -> World:
    home = await new_source(aconn)
    other = await new_source(aconn)
    disabled = await new_source(aconn)
    w = World(aconn, home, other, disabled, datetime.now(UTC))
    return w


def run_scope(w: World) -> EffectiveScope:
    return scope(w.home, w.disabled, principals=ALICE)


async def test_every_case_matches_the_pure_rule(world: World) -> None:
    built = [(label, await setup(world), reason) for label, setup, reason in CASES]
    await set_enabled(world.conn, world.disabled, False)
    now = datetime.now(UTC)
    in_scope = run_scope(world)
    for label, asset_id, reason in built:
        expected = Decision(reason == "visible", reason)  # type: ignore[arg-type]
        got = await evaluator.decide(
            world.conn, ALICE, in_scope, asset_id, freshness=FRESHNESS, clock=lambda: now
        )
        facts = await read_facts(world.conn, asset_id)
        pure = permission_policy.decide(ALICE, in_scope, facts, now, freshness=FRESHNESS)
        assert got == pure == expected, label
    ids = [asset_id for _, asset_id, _ in built]
    shown = await evaluator.visible(
        world.conn, ALICE, in_scope, ids, freshness=FRESHNESS, clock=lambda: now
    )
    assert shown == {asset_id for _, asset_id, reason in built if reason == "visible"}


async def test_set_based_answer_with_a_cache_is_the_same(world: World) -> None:
    built = [(await setup(world), reason) for _, setup, reason in CASES]
    await set_enabled(world.conn, world.disabled, False)
    cache = DecisionCache(60)
    expected = {asset_id for asset_id, reason in built if reason == "visible"}
    for _ in range(2):  # the second round is served from the cache
        shown = await evaluator.visible(
            world.conn,
            ALICE,
            run_scope(world),
            [a for a, _ in built],
            freshness=FRESHNESS,
            cache=cache,
        )
        assert shown == expected
    assert len(cache) > 0


async def test_future_read_at_is_unknown(world: World) -> None:
    asset = await _visible_public(world)
    facts = await read_facts(world.conn, asset)
    assert facts.read_at is not None
    before = facts.read_at - timedelta(seconds=1)
    got = await evaluator.decide(
        world.conn, ALICE, run_scope(world), asset, freshness=FRESHNESS, clock=lambda: before
    )
    assert got.reason == "evidence_unknown"


@pytest.mark.parametrize(
    ("offset", "reason"), [(-1, "visible"), (0, "evidence_stale"), (1, "evidence_stale")]
)
async def test_freshness_boundary_on_stored_evidence(
    world: World, offset: int, reason: str
) -> None:
    asset = await _visible_public(world)
    read_at = (await read_facts(world.conn, asset)).read_at
    assert read_at is not None
    at = read_at + timedelta(days=1, seconds=offset)
    got = await evaluator.decide(
        world.conn, ALICE, run_scope(world), asset, freshness=FRESHNESS, clock=lambda: at
    )
    assert got.reason == reason
    shown = await evaluator.visible(
        world.conn, ALICE, run_scope(world), [asset], freshness=FRESHNESS, clock=lambda: at
    )
    assert shown == ({asset} if reason == "visible" else set())


async def test_per_type_override_applies_to_its_connector_type(aconn: AConn) -> None:
    wiki = await new_source(aconn, connector_type="wiki")
    asset = await new_asset(aconn, wiki)
    await grant(aconn, asset, ["public"], read_at=datetime.now(UTC) - timedelta(minutes=2))
    in_scope = scope(wiki)
    short = permission_policy.Freshness(86_400, {"wiki": 60})
    zero = permission_policy.Freshness(86_400, {"wiki": 0})
    for fresh, reason in (
        (FRESHNESS, "visible"),
        (short, "evidence_stale"),
        (zero, "evidence_stale"),
    ):
        got = await evaluator.decide(aconn, ALICE, in_scope, asset, freshness=fresh)
        assert got.reason == reason


async def test_unknown_ids_and_empty_inputs(world: World) -> None:
    missing = uuid4()
    got = await evaluator.decide(world.conn, ALICE, run_scope(world), missing, freshness=FRESHNESS)
    assert got == Decision(False, "no_evidence")
    asset = await _visible_public(world)
    assert await evaluator.visible(
        world.conn, ALICE, run_scope(world), [missing, asset], freshness=FRESHNESS
    ) == {asset}
    assert (
        await evaluator.visible(world.conn, ALICE, run_scope(world), [], freshness=FRESHNESS)
        == set()
    )
    assert (
        await evaluator.visible(world.conn, ALICE, scope(), [asset], freshness=FRESHNESS) == set()
    )
    not_uuid = await evaluator.decide(
        world.conn,
        ALICE,
        run_scope(world),
        str(asset),  # type: ignore[arg-type]
        freshness=FRESHNESS,
    )
    assert not_uuid.visible is False


# --- criterion 7: failures while reading facts -------------------------------------------------


class RaisingConn:
    """Stands in for a connection whose every statement fails."""

    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def execute(self, *args: object, **kwargs: object) -> object:
        raise self.error


class _Cursor:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    async def fetchall(self) -> list[Any]:
        return self.rows


class MalformedConn:
    """Answers with rows that are not what the query returns."""

    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    async def execute(self, *args: object, **kwargs: object) -> _Cursor:
        return _Cursor(self.rows)


ERRORS = [
    psycopg.OperationalError("connection lost"),
    psycopg.errors.QueryCanceled("statement timeout"),
    RuntimeError("anything"),
    TimeoutError(),
]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
async def test_any_failure_reading_facts_is_invisible(error: Exception) -> None:
    conn: Any = RaisingConn(error)
    in_scope = scope(uuid4())
    got = await evaluator.decide(conn, ALICE, in_scope, uuid4(), freshness=FRESHNESS)
    assert got == Decision(False, "facts_unavailable")
    assert await evaluator.visible(conn, ALICE, in_scope, [uuid4()], freshness=FRESHNESS) == set()


@pytest.mark.parametrize(
    "rows",
    [
        [("too", "short")],
        [(uuid4(), uuid4(), "fake", True, False, uuid4(), "known", 5, datetime.now(UTC))],
        [None],
    ],
)
async def test_malformed_rows_are_invisible(rows: list[Any]) -> None:
    conn: Any = MalformedConn(rows)
    got = await evaluator.decide(conn, ALICE, scope(uuid4()), uuid4(), freshness=FRESHNESS)
    assert got.visible is False
    assert (
        await evaluator.visible(conn, ALICE, scope(uuid4()), [uuid4()], freshness=FRESHNESS)
        == set()
    )


async def test_a_failing_clock_is_invisible(world: World) -> None:
    asset = await _visible_public(world)

    def broken() -> datetime:
        raise OverflowError("clock")

    got = await evaluator.decide(
        world.conn, ALICE, run_scope(world), asset, freshness=FRESHNESS, clock=broken
    )
    assert got == Decision(False, "facts_unavailable")


async def test_the_failure_log_names_only_the_error_class(caplog: pytest.LogCaptureFixture) -> None:
    conn: Any = RaisingConn(RuntimeError("github:team/secret-group"))
    await evaluator.decide(conn, ALICE, scope(uuid4()), uuid4(), freshness=FRESHNESS)
    assert "RuntimeError" in caplog.text
    assert "secret-group" not in caplog.text


class CountingConn:
    """Passes statements to a real connection and counts them."""

    def __init__(self, conn: AConn) -> None:
        self.conn = conn
        self.statements = 0

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.statements += 1
        return await self.conn.execute(*args, **kwargs)


async def test_one_query_per_call(world: World) -> None:
    assets = [await _visible_public(world), await _no_grant(world), await _stale(world)]
    counting = CountingConn(world.conn)
    conn: Any = counting
    got = await evaluator.decide(conn, ALICE, run_scope(world), assets[0], freshness=FRESHNESS)
    assert got.visible
    assert counting.statements == 1
    shown = await evaluator.visible(conn, ALICE, run_scope(world), assets, freshness=FRESHNESS)
    assert shown == {assets[0]}
    assert counting.statements == 2
