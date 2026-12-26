"""``brain.permissions.revision_facts`` (M10-11 criteria 1 to 8, 10 and 12). Real PostgreSQL,
synthetic data only."""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.core.text_policy import MAX_STORED_KEY_BYTES
from brain.permissions import evaluator, revision_facts, source_notes, views
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import VISIBLE
from brain.permissions.revision_facts import (
    MAX_ASSETS,
    UNAVAILABLE,
    RevisionFacts,
    current,
    pinned,
)
from tests.api.test_api_rules import boundaries, session_state
from tests.permissions.leak.test_evaluation_leaks import FailingFacts, FailingViews
from tests.permissions.revision_support import (
    ALICE,
    CAPTURED,
    INVISIBLE,
    TEAM,
    World,
    add_revision,
    new_world,
    one,
    set_state,
)
from tests.permissions.support import FRESHNESS, AConn, grant, new_source, scope, user
from tests.test_architecture import SRC_ROOT

pytestmark = pytest.mark.anyio
NOT_FETCHED = ("failed", "denied", "skipped")


@pytest.fixture
async def world(aconn: AConn) -> World:
    return await new_world(aconn)


@pytest.fixture
async def second(migrated_database_url: str) -> AsyncIterator[AConn]:
    """Another session on the same database."""
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


class Unreadable:
    """A connection on which any use fails."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError("the connection was used")


# --- criterion 1: the facts of the current revision ----------------------------------------------


async def test_current_gives_the_facts_of_the_revision_row(world: World) -> None:
    await world.conn.execute("SET TIME ZONE 'Asia/Tokyo'")  # the session's zone changes nothing
    asset_id = await world.asset()
    link = f"https://e.test/v3/{asset_id}"
    revision_id = await add_revision(world.conn, asset_id, "r3", link=link)
    await grant(world.conn, asset_id, [TEAM])
    facts = (await world.current(asset_id))[asset_id]
    row = await one(
        world.conn,
        "SELECT id, source_revision, fetched_at, canonical_url FROM asset_revisions WHERE id = %s",
        revision_id,
    )
    assert (
        facts.revision_id,
        facts.source_revision,
        facts.captured_at,
        facts.revision_link,
    ) == row
    assert facts.captured_at == CAPTURED
    assert facts.captured_at.tzinfo is UTC
    assert facts.revision_link == link
    asset = await views.get_asset(world.conn, ALICE, world.scope, asset_id, freshness=FRESHNESS)
    assert facts.asset == asset
    assert facts.asset.current_revision_id == revision_id


async def test_a_null_link_is_none(world: World) -> None:
    asset_id = await world.visible()  # r2 has no link; r1, which has one, does not stand in
    assert (await world.current(asset_id))[asset_id].revision_link is None


def test_the_facts_hold_exactly_the_agreed_fields_and_a_short_repr() -> None:
    assert [f.name for f in dataclasses.fields(RevisionFacts)] == [
        "asset",
        "revision_id",
        "source_revision",
        "captured_at",
        "revision_link",
        "newer_at_source",
    ]
    assert RevisionFacts.__dataclass_params__.frozen  # type: ignore[attr-defined]
    asset = views.VisibleAsset(uuid4(), uuid4(), None, "p-mark", "t-mark", "u-mark", None)
    facts = RevisionFacts(asset, uuid4(), "s-mark", CAPTURED, "l-mark", True)
    assert repr(facts) == f"<RevisionFacts asset={asset.id} revision={facts.revision_id}>"


# --- criteria 2 and 4: one answer for every invisible case ---------------------------------------


@pytest.mark.parametrize("case", INVISIBLE)
async def test_an_invisible_asset_is_absent_from_current(world: World, case: str) -> None:
    asset_id = await INVISIBLE[case](world)
    assert await world.current(asset_id) == {}


@pytest.mark.parametrize("case", INVISIBLE)
async def test_an_invisible_asset_is_none_whatever_the_revision(world: World, case: str) -> None:
    asset_id = await INVISIBLE[case](world)
    foreign = await world.visible()
    for name in (f"r1-{asset_id}", f"r2-{asset_id}", "never-recorded", f"r2-{foreign}"):
        assert await world.pinned(asset_id, name) is None, name
        assert await world.pinned(uuid4(), name) is None, name


@pytest.mark.parametrize("status", NOT_FETCHED)
async def test_a_current_revision_that_is_not_fetched(world: World, status: str) -> None:
    asset_id = await world.visible()
    await add_revision(world.conn, asset_id, f"bad-{asset_id}", status=status)
    assert await world.current(asset_id) == {}
    # Decision 2: not even the older fetched revision; nor the current one, nor an unknown one.
    for name in (f"r1-{asset_id}", f"r2-{asset_id}", f"bad-{asset_id}", "never-recorded"):
        assert await world.pinned(asset_id, name) is UNAVAILABLE, name


async def test_no_current_revision(world: World) -> None:
    asset_id = await world.visible()
    await world.conn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (asset_id,)
    )
    assert await world.current(asset_id) == {}
    assert await world.pinned(asset_id, f"r1-{asset_id}") is UNAVAILABLE


async def test_a_current_pointer_to_another_assets_revision(world: World) -> None:
    """The schema refuses such a pointer; the query does not rely on that. Rolled back."""
    asset_id, other = await world.visible(), await world.visible()
    async with world.conn.transaction(force_rollback=True):
        await world.conn.execute("ALTER TABLE assets DROP CONSTRAINT assets_current_revision_fk")
        await world.conn.execute(
            "UPDATE assets SET current_revision_id = "
            "(SELECT current_revision_id FROM assets WHERE id = %s) WHERE id = %s",
            (other, asset_id),
        )
        assert set(await world.current(asset_id, other)) == {other}
        assert await world.pinned(asset_id, f"r1-{asset_id}") is UNAVAILABLE
        assert await world.pinned(asset_id, f"r2-{other}") is UNAVAILABLE


class OddUUID(UUID):
    pass


async def test_ids_that_are_not_exactly_uuids(world: World) -> None:
    asset_id = await world.visible()
    values: list[Any] = [str(asset_id), OddUUID(str(asset_id)), None, 7, [asset_id]]
    assert await world.current(*values) == {}
    for value in values:
        assert await world.pinned(value, f"r2-{asset_id}") is None
    assert set(await world.current(*values, asset_id)) == {asset_id}


async def test_a_mixed_list_gives_exactly_the_visible_fetched_ones(world: World) -> None:
    first, last = await world.visible(), await world.visible()
    failed = await world.visible()
    await add_revision(world.conn, failed, "bad", status="failed")
    hidden = [await case(world) for case in INVISIBLE.values()]
    found = await world.current(last, *hidden, failed, "x", first, last)
    assert list(found) == [last, first]
    assert {key: facts.asset.id for key, facts in found.items()} == {last: last, first: first}


@pytest.mark.parametrize("shape", ["too many", "a set", "a generator", "a dict", "a string"])
async def test_a_bad_list_is_refused_before_any_read(world: World, shape: str) -> None:
    one_id = uuid4()
    values: dict[str, Any] = {
        "too many": [one_id] * (MAX_ASSETS + 1),
        "a set": {one_id},
        "a generator": (value for value in [one_id]),
        "a dict": {one_id: 1},
        "a string": str(one_id),
    }
    conn: Any = Unreadable()
    with pytest.raises(
        ValueError, match=r"^asset ids must be a list or tuple of at most 1000 ids$"
    ):
        await current(conn, ALICE, world.scope, values[shape], freshness=FRESHNESS)


async def test_the_maximum_and_a_tuple_are_accepted(world: World) -> None:
    asset_id = await world.visible()
    ids = (asset_id,) * MAX_ASSETS
    found = await current(world.conn, ALICE, world.scope, ids, freshness=FRESHNESS)
    assert set(found) == {asset_id}


async def test_a_refused_pair_reads_nothing(world: World) -> None:
    asset_id = await world.visible()
    conn: Any = Unreadable()
    wide = user("alice", TEAM, "fake:team/more")
    for subject, chosen in ((wide, world.scope), (ALICE, scope(principals=ALICE))):
        assert await current(conn, subject, chosen, [asset_id], freshness=FRESHNESS) == {}
        name = f"r2-{asset_id}"
        assert await pinned(conn, subject, chosen, asset_id, name, freshness=FRESHNESS) is None
    assert await current(conn, ALICE, world.scope, [], freshness=FRESHNESS) == {}


# --- criteria 3 and 5: a pinned revision ---------------------------------------------------------


async def test_pinned_gives_the_named_revision(world: World) -> None:
    asset_id = await world.visible()
    old = await world.pinned(asset_id, f"r1-{asset_id}")
    assert isinstance(old, RevisionFacts)
    row = await one(
        world.conn,
        "SELECT id FROM asset_revisions WHERE asset_id = %s AND source_revision = %s",
        asset_id,
        f"r1-{asset_id}",
    )
    assert old.revision_id == row[0]
    assert old.source_revision == f"r1-{asset_id}"
    assert old.captured_at == CAPTURED
    assert old.captured_at.tzinfo is UTC
    assert old.revision_link == f"https://e.test/1/{asset_id}"
    newest = await world.pinned(asset_id, f"r2-{asset_id}")
    assert newest == (await world.current(asset_id))[asset_id]
    assert isinstance(newest, RevisionFacts)
    assert old.asset == newest.asset
    assert old.asset.current_revision_id == newest.revision_id != old.revision_id
    assert newest.captured_at == CAPTURED + timedelta(days=1)


async def test_an_unknown_or_foreign_revision_is_unavailable(world: World) -> None:
    asset_id, other = await world.visible(), await world.visible()
    assert await world.pinned(asset_id, "never-recorded") is UNAVAILABLE
    assert isinstance(await world.pinned(other, f"r1-{other}"), RevisionFacts)
    assert await world.pinned(asset_id, f"r1-{other}") is UNAVAILABLE
    assert await world.pinned(asset_id, f"r2-{other}") is UNAVAILABLE
    # The name is matched exactly.
    assert await world.pinned(asset_id, f"R1-{asset_id}") is UNAVAILABLE
    assert await world.pinned(asset_id, f"r1-{asset_id} ") is UNAVAILABLE


@pytest.mark.parametrize("status", NOT_FETCHED)
async def test_a_named_revision_that_is_not_fetched_is_unavailable(
    world: World, status: str
) -> None:
    asset_id = await world.visible()
    await add_revision(world.conn, asset_id, "bad", status=status, make_current=False)
    assert await world.pinned(asset_id, "bad") is UNAVAILABLE
    assert isinstance(await world.pinned(asset_id, f"r1-{asset_id}"), RevisionFacts)


# --- criterion 6: the current evidence decides, and that of an older revision only refuses --------


async def test_the_evidence_of_a_revision_refuses_and_never_grants(world: World) -> None:
    """M10-17 replaces decision 1 of M10-11 for an older revision: the evidence recorded for it
    takes it from who is let in now, and gives nothing to who is not."""
    others = "fake:team/others"
    for then, now in ((TEAM, others), (others, TEAM), (TEAM, TEAM)):
        asset_id = await world.asset(then=then)
        await grant(world.conn, asset_id, [now])
        assert (asset_id in await world.current(asset_id)) is (now == TEAM)
        found = await world.pinned(asset_id, f"r1-{asset_id}")
        if now != TEAM:
            assert found is None
        elif then != TEAM:
            assert found is UNAVAILABLE
        else:
            assert isinstance(found, RevisionFacts)


async def test_the_evidence_a_revision_was_stored_under_says_nothing(world: World) -> None:
    """``asset_revisions.evidence_id`` is what was current when the text was stored: that of the
    text before. A revision without a row of its own is unavailable, also to whom that names."""
    asset_id = await world.visible()
    await add_revision(world.conn, asset_id, "then", make_current=False)
    stored = await one(
        world.conn,
        "SELECT e.principals FROM asset_revisions r JOIN permission_evidence e "
        "ON e.id = r.evidence_id WHERE r.asset_id = %s AND r.source_revision = 'then'",
        asset_id,
    )
    assert stored == ([TEAM],)
    assert asset_id in await world.current(asset_id)
    assert await world.pinned(asset_id, "then") is UNAVAILABLE


# --- criterion 7: the revision's text ------------------------------------------------------------


class OddStr(str):
    pass


@pytest.mark.parametrize(
    "value",
    [
        None,
        7,
        b"r1",
        OddStr("r1"),
        "",
        " \t\n",
        "r\x00",
        "r\ud800",
        "r" * (MAX_STORED_KEY_BYTES + 1),
        "\u00e9" * (MAX_STORED_KEY_BYTES // 2 + 1),
    ],
    ids=[
        "none",
        "int",
        "bytes",
        "subclass",
        "empty",
        "blank",
        "nul",
        "surrogate",
        "long",
        "long in bytes",
    ],
)
async def test_a_bad_revision_text_is_refused_before_any_read(value: Any) -> None:
    conn: Any = Unreadable()
    source = uuid4()
    for chosen in (scope(source, principals=ALICE), scope()):  # an answered and a refused pair
        with pytest.raises(ValueError, match=r"^the source revision is not valid$"):
            await pinned(conn, ALICE, chosen, uuid4(), value, freshness=FRESHNESS)


async def test_the_longest_text_is_accepted(world: World) -> None:
    asset_id = await world.visible()
    assert await world.pinned(asset_id, "r" * MAX_STORED_KEY_BYTES) is UNAVAILABLE


# --- criterion 8: newer at the source ------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "reason", "newer"),
    [
        ("stale", "newer_revision", True),
        ("stale", None, True),
        ("indexed", None, False),
        ("failed", "newer_revision", False),
        (None, None, False),
    ],
)
async def test_newer_at_source_is_the_stale_state(
    world: World, state: str | None, reason: str | None, newer: bool
) -> None:
    asset_id = await world.visible()
    if state is not None:
        await set_state(world.conn, asset_id, state, reason)
    facts = (await world.current(asset_id))[asset_id]
    older = await world.pinned(asset_id, f"r1-{asset_id}")
    assert isinstance(older, RevisionFacts)
    assert facts.newer_at_source is older.newer_at_source is newer
    assert "newer_revision" not in str([dataclasses.asdict(facts), dataclasses.asdict(older)])


# --- scope 3 and criterion 10: order, errors, snapshot -------------------------------------------


class AfterRows:
    """The given connection; once, right after the facts' own query, ``then`` runs."""

    def __init__(self, inner: AConn, then: Any) -> None:
        self.inner = inner
        self.then = then

    async def execute(self, query: Any, params: Any = None) -> Any:
        cursor = await self.inner.execute(query, params)
        if self.then is not None and b"asset_revisions" in query:
            then, self.then = self.then, None
            await then()
        return cursor


async def test_the_decision_is_taken_after_the_rows(world: World, second: AConn) -> None:
    asset_id, kept = await world.visible(), await world.visible()

    async def revoke() -> None:
        await grant(second, asset_id, ["fake:team/others"])

    hooked = AfterRows(world.conn, revoke)
    assert set(await world.current(asset_id, kept, conn=hooked)) == {kept}
    assert hooked.then is None
    await grant(world.conn, asset_id, [TEAM])
    assert isinstance(await world.pinned(asset_id, f"r1-{asset_id}"), RevisionFacts)
    hooked = AfterRows(world.conn, revoke)
    assert await world.pinned(asset_id, f"r1-{asset_id}", conn=hooked) is None
    assert hooked.then is None


async def test_a_revocation_ends_a_cached_decision(world: World) -> None:
    asset_id, cache = await world.visible(), DecisionCache(3600)
    name = f"r1-{asset_id}"

    async def both() -> tuple[bool, bool]:
        many = await current(
            world.conn, ALICE, world.scope, [asset_id], freshness=FRESHNESS, cache=cache
        )
        single = await pinned(
            world.conn, ALICE, world.scope, asset_id, name, freshness=FRESHNESS, cache=cache
        )
        assert single is None or isinstance(single, RevisionFacts)
        return asset_id in many, single is not None

    assert await both() == await both() == (True, True)
    assert len(cache) == 1
    await grant(world.conn, asset_id, ["fake:team/others"])
    assert await both() == (False, False)


async def test_an_evaluator_failure_is_invisible_and_an_own_failure_propagates(
    world: World,
) -> None:
    asset_id = await world.visible()
    facts = FailingFacts(world.conn)
    assert await world.current(asset_id, conn=facts) == {}
    assert await world.pinned(asset_id, f"r1-{asset_id}", conn=facts) is None
    assert await world.pinned(asset_id, "never-recorded", conn=facts) is None
    assert facts.failed == 3
    own = FailingViews(world.conn)
    with pytest.raises(psycopg.OperationalError):
        await world.current(asset_id, conn=own)
    with pytest.raises(psycopg.OperationalError):
        await world.pinned(asset_id, f"r1-{asset_id}", conn=own)


async def test_the_own_queries_keep_only_live_assets_of_the_scope(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Standing rule 2, defence in depth: also with an evaluator that allowed everything."""

    async def allow(*args: Any, **kwargs: Any) -> Any:
        return VISIBLE

    async def allow_all(conn: Any, subject: Any, chosen: Any, ids: Any, **kwargs: Any) -> set[Any]:
        return set(ids)

    hidden = [await INVISIBLE[case](world) for case in ("deleted", "tombstone", "out of scope")]
    control = await INVISIBLE["no grant"](world)
    monkeypatch.setattr(evaluator, "decide", allow)
    monkeypatch.setattr(evaluator, "visible", allow_all)
    assert set(await world.current(*hidden, control)) == {control}  # the stub is in force
    for asset_id in hidden:
        assert await world.pinned(asset_id, f"r1-{asset_id}") is None
    assert isinstance(await world.pinned(control, f"r1-{control}"), RevisionFacts)


async def test_both_read_in_the_callers_snapshot(world: World, second: AConn) -> None:
    asset_id = await world.visible()
    conn = world.conn
    await conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    before = await world.current(asset_id)
    await add_revision(second, asset_id, "r3")
    await grant(second, asset_id, ["fake:team/others"])
    assert await world.current(asset_id) == before
    assert before[asset_id].source_revision == f"r2-{asset_id}"
    assert await world.pinned(asset_id, "r3") is UNAVAILABLE
    partial = await source_notes.partial_sources(conn, ALICE, world.scope, [world.source])
    assert partial == {world.source}
    assert conn.info.transaction_status == TransactionStatus.INTRANS
    await conn.execute("COMMIT")
    assert await world.current(asset_id) == {}


# --- criteria 10 and 12: static checks -----------------------------------------------------------


@pytest.mark.parametrize("module", [revision_facts, source_notes])
def test_the_modules_hold_no_transaction_connection_or_other_boundary_break(module: Any) -> None:
    name = module.__name__.rpartition(".")[2] + ".py"
    source = (SRC_ROOT / "permissions" / name).read_text(encoding="utf-8")
    assert boundaries({name: source}) == []
    assert session_state(name, source) == []
    imported = {
        node.module or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    brain = {value for value in imported if value.split(".")[0] == "brain"}
    assert brain
    assert all(value.startswith(("brain.core", "brain.permissions")) for value in brain)
    assert "evidence_id" not in {
        node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)
    }


async def test_a_source_out_of_the_scope_is_never_named_to_the_database(world: World) -> None:
    """The rows are asked of the scope's sources only."""
    outside = await new_source(world.conn)
    asset_id = await world.asset(source=outside)
    await grant(world.conn, asset_id, ["public"])
    seen: list[Any] = []

    class Recording:
        async def execute(self, query: Any, params: Any = None) -> Any:
            seen.append(params)
            return await world.conn.execute(query, params)

    assert await world.current(asset_id, conn=Recording()) == {}
    assert seen[0][1] == [world.source]
