"""Revocation and the decision cache (M03-2 criteria 5 and 6), on real PostgreSQL where it matters.

No test sleeps: time is an injected clock. Synthetic principals only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.permissions import evaluator
from brain.permissions.decision_cache import (
    CacheKey,
    DecisionCache,
    key_for,
    principals_digest,
    scope_digest,
)
from brain.permissions.permission_policy import VISIBLE, Decision, Freshness, invisible
from tests.permissions.support import (
    DAY,
    FRESHNESS,
    change,
    facts,
    grant,
    new_asset,
    new_source,
    scope,
    service,
    set_enabled,
    user,
)

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
ALICE = user("alice", "github:team/x")


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


async def granted(conn: AConn, principals: list[str]) -> tuple[UUID, UUID]:
    source = await new_source(conn)
    asset = await new_asset(conn, source)
    await grant(conn, asset, principals)
    return source, asset


@pytest.mark.parametrize("cached", [False, True], ids=["no-cache", "cache"])
async def test_revocation_is_seen_by_the_next_decision(aconn: AConn, cached: bool) -> None:
    source, asset = await granted(aconn, ["github:team/x", "github:team/y"])
    cache = DecisionCache(3600) if cached else None
    in_scope = scope(source)

    async def reason() -> str:
        got = await evaluator.decide(
            aconn, ALICE, in_scope, asset, freshness=FRESHNESS, cache=cache
        )
        shown = await evaluator.visible(
            aconn, ALICE, in_scope, [asset], freshness=FRESHNESS, cache=cache
        )
        assert (asset in shown) is got.visible
        return got.reason

    assert await reason() == "visible"
    assert await reason() == "visible"  # served from the cache when there is one
    await grant(aconn, asset, ["github:team/y"])  # new evidence without alice's principal
    assert await reason() == "no_grant"
    await grant(aconn, asset, [], status="unknown")
    assert await reason() == "evidence_unknown"


@pytest.mark.parametrize("cached", [False, True], ids=["no-cache", "cache"])
async def test_deletion_and_disabling_are_seen_by_the_next_decision(
    aconn: AConn, cached: bool
) -> None:
    source, asset = await granted(aconn, ["public"])
    cache = DecisionCache(3600) if cached else None
    in_scope = scope(source)

    async def reason() -> str:
        got = await evaluator.decide(
            aconn, ALICE, in_scope, asset, freshness=FRESHNESS, cache=cache
        )
        return got.reason

    assert await reason() == "visible"
    await set_enabled(aconn, source, False)
    assert await reason() == "out_of_scope"
    await set_enabled(aconn, source, True)
    assert await reason() == "visible"
    await change(aconn, source, asset, "deleted")
    assert await reason() == "deleted"


async def test_cached_entry_never_outlives_the_freshness_window(aconn: AConn) -> None:
    source, asset = await granted(aconn, ["public"])
    read_at = datetime.now(UTC) - timedelta(seconds=1)
    await grant(aconn, asset, ["public"], read_at=read_at)
    clock = Clock(read_at + timedelta(days=1, seconds=-10))
    cache = DecisionCache(3600)
    in_scope = scope(source)

    async def reason() -> str:
        got = await evaluator.decide(
            aconn, ALICE, in_scope, asset, freshness=FRESHNESS, cache=cache, clock=clock
        )
        return got.reason

    assert await reason() == "visible"
    assert len(cache) == 1
    clock.now += timedelta(seconds=9)
    assert await reason() == "visible"
    clock.now += timedelta(seconds=1)  # exactly one window after read_at
    assert await reason() == "evidence_stale"


async def test_cache_never_shares_decisions_between_subjects(aconn: AConn) -> None:
    source, asset = await granted(aconn, ["github:team/x"])
    cache = DecisionCache(3600)
    in_scope = scope(source)
    # Identity strings chosen so a naive concatenation of the sorted principals is equal.
    holder = user("u", "github:team/x", "github:team/y")
    lookalike = user("u", "github:team/xgithub:team/y")
    assert "".join(sorted(p.value for p in holder.principals)) == "".join(
        sorted(p.value for p in lookalike.principals)
    )
    first = await evaluator.decide(aconn, holder, in_scope, asset, freshness=FRESHNESS, cache=cache)
    second = await evaluator.decide(
        aconn, lookalike, in_scope, asset, freshness=FRESHNESS, cache=cache
    )
    assert first.reason == "visible"
    assert second.reason == "no_grant"
    # A service and a user with the same identity string.
    svc = service("x")
    usr = user("x")
    assert principals_digest(svc.principals) != principals_digest(usr.principals)
    for subject in (svc, usr, user("X")):
        got = await evaluator.decide(
            aconn, subject, in_scope, asset, freshness=FRESHNESS, cache=cache
        )
        assert got.reason == "no_grant"


async def test_cache_is_keyed_on_scope(aconn: AConn) -> None:
    source, asset = await granted(aconn, ["public"])
    cache = DecisionCache(3600)
    inside = await evaluator.decide(
        aconn, ALICE, scope(source), asset, freshness=FRESHNESS, cache=cache
    )
    outside = await evaluator.decide(
        aconn, ALICE, scope(uuid4()), asset, freshness=FRESHNESS, cache=cache
    )
    assert inside.visible
    assert outside.reason == "out_of_scope"


# --- the cache on its own --------------------------------------------------------------------

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


BASE_KEY = key_for(ALICE.principals, scope(UUID(int=1)), facts(UUID(int=1)), FRESHNESS)


def a_key(**changes: Any) -> CacheKey:
    return CacheKey(**{**BASE_KEY.__dict__, **changes})


def test_key_covers_every_input() -> None:
    src = uuid4()
    f = facts(src)
    key = key_for(ALICE.principals, scope(src), f, FRESHNESS)
    assert key.asset_id == f.asset_id
    assert key.evidence_id == f.evidence_id
    assert key.deleted is False
    assert key.source_enabled is True
    assert key.window == timedelta(days=1)
    assert key != key_for(user("bob", "github:team/x").principals, scope(src), f, FRESHNESS)
    assert key != key_for(ALICE.principals, scope(src, uuid4()), f, FRESHNESS)
    assert key != key_for(ALICE.principals, scope(src, principals=ALICE), f, FRESHNESS)
    assert key != key_for(ALICE.principals, scope(src), f, Freshness(3600))
    # The window of the asset's own connector type, not the default.
    assert key == key_for(ALICE.principals, scope(src), f, Freshness(DAY, {"wiki": 60}))
    assert key != key_for(ALICE.principals, scope(src), f, Freshness(3600, {"fake": DAY - 1}))
    assert scope_digest(scope(src)) != scope_digest(scope(src, principals=ALICE))


def test_lifetime_is_the_shorter_of_setting_and_freshness() -> None:
    cache = DecisionCache(60)
    key = a_key()
    cache.put(key, VISIBLE, NOW, timedelta(seconds=10))
    assert cache.get(key, NOW + timedelta(seconds=9)) == VISIBLE
    assert cache.get(key, NOW + timedelta(seconds=10)) is None
    cache.put(key, VISIBLE, NOW, timedelta(days=1))
    assert cache.get(key, NOW + timedelta(seconds=59)) == VISIBLE
    assert cache.get(key, NOW + timedelta(seconds=60)) is None


def test_nothing_is_kept_without_remaining_freshness_or_when_disabled() -> None:
    cache = DecisionCache(60)
    cache.put(a_key(), VISIBLE, NOW, timedelta(0))
    cache.put(a_key(), VISIBLE, NOW, timedelta(seconds=-5))
    assert len(cache) == 0
    off = DecisionCache(0)
    off.put(a_key(), VISIBLE, NOW, timedelta(days=1))
    assert len(off) == 0
    assert off.get(a_key(), NOW) is None


def test_facts_unavailable_is_never_cached() -> None:
    cache = DecisionCache(60)
    cache.put(a_key(), invisible("facts_unavailable"), NOW, timedelta(days=1))
    assert len(cache) == 0


def test_a_clock_that_goes_back_misses() -> None:
    cache = DecisionCache(60)
    cache.put(a_key(), VISIBLE, NOW, timedelta(days=1))
    assert cache.get(a_key(), NOW - timedelta(seconds=1)) is None


def test_new_evidence_or_deletion_misses() -> None:
    cache = DecisionCache(60)
    cache.put(a_key(), VISIBLE, NOW, timedelta(days=1))
    assert cache.get(a_key(evidence_id=uuid4()), NOW) is None
    assert cache.get(a_key(deleted=True), NOW) is None
    assert cache.get(a_key(source_enabled=False), NOW) is None
    assert cache.get(a_key(window=timedelta(hours=1)), NOW) is None
    assert cache.get(a_key(), NOW) == VISIBLE


def test_size_is_bounded() -> None:
    cache = DecisionCache(60, max_entries=2)
    keys = [a_key(asset_id=uuid4()) for _ in range(3)]
    for key in keys:
        cache.put(key, Decision(False, "no_grant"), NOW, timedelta(days=1))
    assert len(cache) == 2
    assert cache.get(keys[0], NOW) is None
    cache.clear()
    assert len(cache) == 0


@pytest.mark.parametrize("bad", [-1, 1.5, True])
def test_invalid_cache_lifetime_is_refused(bad: object) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        DecisionCache(bad)  # type: ignore[arg-type]


def test_keys_hold_no_principal() -> None:
    key = key_for(
        user("alice", "github:team/secret").principals, scope(uuid4()), facts(uuid4()), FRESHNESS
    )
    assert b"secret" not in key.principals
    assert "secret" not in repr(key)


async def test_a_shorter_window_never_gets_a_decision_made_under_a_longer_one(
    aconn: AConn,
) -> None:
    """Amendment M02-10 5: one cache, a one-day and a one-hour caller, evidence two hours old."""
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    await grant(aconn, asset, ["github:team/x"], read_at=datetime.now(UTC) - timedelta(hours=2))
    cache = DecisionCache(3600)
    in_scope = scope(source)
    long = await evaluator.decide(
        aconn, ALICE, in_scope, asset, freshness=Freshness(DAY), cache=cache
    )
    assert long.reason == "visible"
    assert len(cache) == 1
    short = await evaluator.decide(
        aconn, ALICE, in_scope, asset, freshness=Freshness(3600), cache=cache
    )
    assert short.reason == "evidence_stale"
    shown = await evaluator.visible(
        aconn, ALICE, in_scope, [asset], freshness=Freshness(3600), cache=cache
    )
    assert shown == set()
