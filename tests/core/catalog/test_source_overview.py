"""``source_overview`` (M13-4 criteria 7, 8 and 10) on real PostgreSQL: every field against the
seeded rows, nothing else in the answer, and one snapshot. Synthetic data only."""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Iterable
from dataclasses import astuple
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import secret_bindings, source_overview, sources
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.source_overview import Run, SourceOverview, overview, recent_runs
from brain.core.catalog.source_removal import remove
from tests.core.catalog.removal_support import AConn, bind_it, open_connections

pytestmark = pytest.mark.anyio
T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
SNAPSHOT = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


def at(minute: int) -> datetime:
    return T0 + timedelta(minutes=minute)


def run(
    kind: str, status: str, start: int, end: int | None = None, error: str | None = None
) -> Run:
    return Run(kind, status, at(start), None if end is None else at(end), error)


async def seed(conn: AConn, source_id: UUID, runs: Iterable[Run], **counts: Any) -> None:
    for each in runs:
        stored = dict(counts)
        if each.error_class is not None:
            stored["error_class"] = each.error_class
        await conn.execute(
            "INSERT INTO sync_runs (source_id, kind, status, started_at, finished_at, counts) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (
                source_id,
                each.kind,
                each.status,
                each.started_at,
                each.finished_at,
                json.dumps(stored),
            ),
        )


async def add(conn: AConn, name: str, *, enabled: bool = True, **config: Any) -> sources.Source:
    return await sources.upsert(
        conn, name=name, connector_type="fake", config=config, enabled=enabled
    )


async def one_of(conn: AConn, name: str) -> SourceOverview:
    found = await overview(conn, settings_named=None, include_removed=True)
    (each,) = [row for row in found if row.name == name]
    return each


# --- M13-7 decision 12: settings that Python cannot represent -------------------------------------


@pytest.mark.parametrize(
    "form",
    [f'{{"a_ref": "x", "n": {"7" * 5000}}}', f'{{"a_ref": "x", "in": [{"7" * 400}.5]}}'],
    ids=["an integer", "a fraction"],
)
@pytest.mark.parametrize("bound", [False, True])
async def test_an_unreadable_row_is_marked_and_hides_no_other(
    own_database_url: str, form: str, bound: bool
) -> None:
    async with open_connections(own_database_url, 1) as (conn,):
        good = await add(conn, "good", a_ref="x")
        bad = await add(conn, "bad", a_ref="x")
        if bound:
            await bind_it(conn, bad, "x")
        await seed(conn, bad.id, [run("backfill", "succeeded", 1, 2)])
        before = await one_of(conn, "bad")
        assert (before.unreadable, before.secret_names) == (False, ("x",))
        kept = await one_of(conn, "good")
        await conn.execute("UPDATE sources SET config = %s::jsonb WHERE id = %s", (form, bad.id))
        found = await one_of(conn, "bad")
        assert (found.unreadable, found.secret_names, found.binding_state) == (True, (), "outdated")
        assert found.approved_names == before.approved_names == (("x",) if bound else ())
        assert (found.id, found.state, found.last_sync) == (bad.id, "on", before.last_sync)
        assert await one_of(conn, "good") == kept
        assert kept.id == good.id


# --- criterion 7: the table -------------------------------------------------------------------

FAILED = run("incremental", "failed", 30, 31, "PermissionError")
RUNS: dict[str, tuple[list[Run], Run | None, Run | None, datetime | None, datetime | None]] = {
    # name: (runs, last sync, last reconcile, end of last good sync, end of last good reconcile)
    "never": ([], None, None, None, None),
    "running": (
        [run("backfill", "running", 1)],
        run("backfill", "running", 1),
        None,
        None,
        None,
    ),
    "failed": ([FAILED], FAILED, None, None, None),
    "succeeded-then-failed": (
        [run("incremental", "succeeded", 10, 12), FAILED],
        FAILED,
        None,
        at(12),
        None,
    ),
    # Started first, ended last: "latest" is by the start, for the run and for the success.
    "overlapping": (
        [run("incremental", "succeeded", 10, 50), run("incremental", "succeeded", 20, 25)],
        run("incremental", "succeeded", 20, 25),
        None,
        at(25),
        None,
    ),
    "overlapping-kinds": (
        [run("backfill", "succeeded", 10, 50), run("incremental", "succeeded", 20, 25)],
        run("incremental", "succeeded", 20, 25),
        None,
        at(25),
        None,
    ),
    "backfill-newer": (
        [run("incremental", "succeeded", 1, 2), run("backfill", "running", 5)],
        run("backfill", "running", 5),
        None,
        at(2),
        None,
    ),
    "incremental-newer": (
        [run("backfill", "succeeded", 1, 2), run("incremental", "succeeded", 5, 6)],
        run("incremental", "succeeded", 5, 6),
        None,
        at(6),
        None,
    ),
    "reconcile-only": (
        [run("reconcile", "succeeded", 1, 4), run("reconcile", "failed", 7, 8, "TimeoutError")],
        None,
        run("reconcile", "failed", 7, 8, "TimeoutError"),
        None,
        at(4),
    ),
    "both": (
        [run("reconcile", "succeeded", 9, 11), run("incremental", "succeeded", 1, 3)],
        run("incremental", "succeeded", 1, 3),
        run("reconcile", "succeeded", 9, 11),
        at(3),
        at(11),
    ),
}


@pytest.mark.parametrize("case", RUNS)
async def test_the_latest_runs_of_a_source(aconn: AConn, case: str) -> None:
    runs, sync, reconcile, sync_ok, reconcile_ok = RUNS[case]
    row = await add(aconn, f"{case}-{uuid4()}")
    await seed(aconn, row.id, runs, added=3)
    found = await one_of(aconn, row.name)
    assert found == SourceOverview(
        id=row.id,
        name=row.name,
        connector_type="fake",
        schedule=None,
        reconcile_schedule=None,
        state="on",
        removed_at=None,
        secret_names=(),
        binding_state=None,
        last_sync=sync,
        last_reconcile=reconcile,
        last_sync_success_at=sync_ok,
        last_reconcile_success_at=reconcile_ok,
        updated_at=row.updated_at,
        approved_at=None,
        approved_names=(),
    )


async def test_every_state_and_the_removed_ones_only_when_asked_for(own_database_url: str) -> None:
    async with open_connections(own_database_url, 1) as (conn,):
        rows = {
            name: await add(conn, name, enabled=enabled)
            for name, enabled in (
                ("on-with-a-run", True),
                ("on-new", True),
                ("off", False),
                ("off-reconciled", False),
                ("draft", False),
                ("a-removed", True),
                ("removed-with-a-run", True),
            )
        }
        for name in ("on-with-a-run", "off", "removed-with-a-run"):
            await seed(conn, rows[name].id, [run("backfill", "running", 1)])
        await seed(conn, rows["off-reconciled"].id, [run("reconcile", "running", 1)])
        for name in ("a-removed", "removed-with-a-run"):
            await remove(conn, rows[name].id)
        expected = [
            ("draft", "draft"),
            ("off", "off"),
            ("off-reconciled", "off"),
            ("on-new", "on"),
            ("on-with-a-run", "on"),
        ]
        shown = await overview(conn, settings_named=None)
        assert [(each.name, each.state) for each in shown] == expected
        assert all(each.removed_at is None for each in shown)
        with_removed = await overview(conn, settings_named=None, include_removed=True)
        assert [(each.name, each.state) for each in with_removed] == [
            ("a-removed", "removed"),
            *expected,
            ("removed-with-a-run", "removed"),
        ]
        stored = await sources.get_by_name(conn, "removed-with-a-run")
        assert stored is not None
        assert with_removed[-1].removed_at == stored.removed_at is not None
        assert with_removed[-1].last_sync == run("backfill", "running", 1)


async def test_the_schedules_and_every_binding_state(aconn: AConn) -> None:
    refs = {"credential_ref": "b_token", "sites": [{"site_ref": "a_token"}]}
    made: dict[str, sources.Source] = {}
    for label in ("none", "outdated", "partial", "complete", "platform"):
        made[label] = await sources.upsert(
            aconn,
            name=f"{label}-{uuid4()}",
            connector_type="fake",
            config=refs,
            schedule="*/5 * * * *",
            reconcile_schedule="0 3 * * *",
        )
    for label in ("outdated", "complete", "platform"):
        await bind_it(aconn, made[label], "a_token", "b_token")
    await bind_it(aconn, made["partial"], "a_token")
    changed = {**refs, "base": "elsewhere"}
    await sources.upsert(aconn, name=made["outdated"].name, connector_type="fake", config=changed)
    found = {row.id: row for row in await overview(aconn, settings_named=None)}
    states = {label: found[row.id].binding_state for label, row in made.items()}
    assert states == {
        "none": "none",
        "outdated": "outdated",
        "partial": "partial",
        "complete": None,
        "platform": None,
    }
    assert {found[row.id].secret_names for row in made.values()} == {("a_token", "b_token")}
    complete = found[made["complete"].id]
    assert (complete.schedule, complete.reconcile_schedule) == ("*/5 * * * *", "0 3 * * *")
    # The name a setting takes for the platform is no source's, so the binding covers only a part.
    again = {row.id: row for row in await overview(aconn, settings_named="b_token")}
    assert again[made["platform"].id].binding_state == "partial"


async def test_list_all_gives_what_get_gives(aconn: AConn) -> None:
    bound = [await add(aconn, f"bound-{uuid4()}", credential_ref="a_token") for _ in range(2)]
    unbound = await add(aconn, f"unbound-{uuid4()}", credential_ref="a_token")
    for row in bound:
        await bind_it(aconn, row)
    found = await secret_bindings.list_all(aconn)
    for row in bound:
        assert found[row.id] == await secret_bindings.get(aconn, row.id)
    assert unbound.id not in found


async def test_when_the_settings_as_they_are_were_approved(aconn: AConn) -> None:
    """``docs/work/M13-40.md`` decision 1: an approval for other settings is none, but for settings
    that cannot be read it counts as it is. ``updated_at`` is that of the row in each case."""
    row = await add(aconn, f"bound-{uuid4()}", credential_ref="a_token")

    async def times() -> tuple[datetime, datetime | None]:
        found = await one_of(aconn, row.name)
        (only,) = await overview(aconn, settings_named=None, source_id=row.id)
        assert only == found
        return found.updated_at, found.approved_at

    async def held() -> tuple[Any, ...]:
        cursor = await aconn.execute(
            "SELECT s.updated_at, b.bound_at FROM sources AS s "
            "LEFT JOIN source_secret_bindings AS b ON b.source_id = s.id WHERE s.id = %s",
            (row.id,),
        )
        (one,) = await cursor.fetchall()
        return tuple(one)

    assert await times() == (row.updated_at, None) == await held()
    await bind_it(aconn, row)
    bound = await secret_bindings.get_bound(aconn, row.id)
    assert bound is not None
    assert await times() == (row.updated_at, bound.bound_at) == await held()
    assert bound == (await secret_bindings.list_bound(aconn))[row.id]
    assert bound.binding == await secret_bindings.get(aconn, row.id)
    await aconn.execute(
        "UPDATE sources SET config = config || '{\"n\": 1}', updated_at = now() WHERE id = %s",
        (row.id,),
    )
    changed, approval = await held()
    assert approval == bound.bound_at  # it is there, for the other settings
    assert await times() == (changed, None)
    assert changed > row.updated_at
    await aconn.execute(
        "UPDATE sources SET config = ('{\"n\": ' || repeat('7', 5000) || '}')::jsonb WHERE id = %s",
        (row.id,),
    )
    assert await times() == (changed, bound.bound_at)
    await secret_bindings.unbind(aconn, row.id)
    assert await times() == (changed, None)
    assert await secret_bindings.get_bound(aconn, row.id) is None


async def test_recent_runs_newest_first_up_to_the_limit(aconn: AConn) -> None:
    row, other = await add(aconn, f"r-{uuid4()}"), await add(aconn, f"r-{uuid4()}")
    runs = [
        run("backfill", "succeeded", 1, 90),  # ends last: the order is by the start
        run("incremental", "failed", 5, 6, "ValueError"),
        run("reconcile", "succeeded", 9, 10),
        run("incremental", "running", 12),
    ]
    await seed(aconn, row.id, [runs[2], runs[0], runs[3], runs[1]], added=1)
    await seed(aconn, other.id, [run("backfill", "running", 99)])
    assert await recent_runs(aconn, row.id, 100) == runs[::-1]
    assert await recent_runs(aconn, row.id, 2) == [runs[3], runs[2]]
    assert await recent_runs(aconn, row.id, 1) == [runs[3]]
    assert await recent_runs(aconn, uuid4(), 5) == []


@pytest.mark.parametrize("limit", [0, 101, -1, True, False, "5", 5.0, None])
async def test_recent_runs_refuses_a_limit_that_is_none(aconn: AConn, limit: Any) -> None:
    with pytest.raises(InvalidInput, match="1 to 100"):
        await recent_runs(aconn, uuid4(), limit)


# --- criterion 8: nothing else leaves ---------------------------------------------------------

CANARY = "canary7f3a"


async def test_no_canary_reaches_a_value_a_repr_a_log_or_an_exception(
    aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    row = await add(
        aconn, f"c-{uuid4()}", base_url=f"https://{CANARY}.invalid", credential_ref="a_token"
    )
    counts = {f"{CANARY}_key": 1, "note": CANARY}
    runs = [run("incremental", "failed", 3, 4, "ValueError"), run("reconcile", "running", 5)]
    await seed(aconn, row.id, runs, **counts)
    await aconn.execute(
        "INSERT INTO jobs (kind, payload, idempotency_key, state, attempts, run_after, last_error, "
        "created_at, updated_at) VALUES ('sync', jsonb_build_object('source_id', %s::text, 'x', "
        "%s::text), %s, 'failed', 1, now(), %s, now(), now())",
        (str(row.id), CANARY, f"sync:{row.id}:{CANARY}", CANARY),
    )
    await aconn.execute(
        "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) "
        "VALUES (%s, to_jsonb(%s::text), now())",
        (row.id, CANARY),
    )
    collection = await sources.upsert_collection(aconn, row.id, f"{CANARY}-c", f"{CANARY} name")
    await aconn.execute(
        "INSERT INTO assets (source_id, collection_id, external_id, path, title) "
        "VALUES (%s, %s, %s, %s, %s)",
        (row.id, collection.id, f"{CANARY}-a", f"{CANARY}/a.md", f"{CANARY} title"),
    )
    found = await one_of(aconn, row.name)
    recent = await recent_runs(aconn, row.id, 100)
    assert found.last_sync == runs[0]
    assert recent == runs[::-1]
    with pytest.raises(InvalidInput) as refused:
        await recent_runs(aconn, row.id, 0)
    async with aconn.transaction(force_rollback=True):
        await aconn.execute("ALTER TABLE sync_runs RENAME TO sync_runs_away")
        with pytest.raises(psycopg.errors.UndefinedTable) as broken:
            await overview(aconn, settings_named=None)
    said: list[object] = [astuple(found), *(astuple(each) for each in recent), caplog.text]
    said += [repr(refused.value), repr(broken.value), str(broken.value)]
    said += [record.__dict__ for record in caplog.records]
    assert CANARY not in repr(said)

    # A repr shows the source id at most.
    assert repr(found) == str(found) == f"<SourceOverview {row.id}>"
    assert repr(recent) == "[<Run>, <Run>]"
    assert row.name not in repr([found, recent])


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ('"has a space"', "Exception"),
        (json.dumps("x" * 101), "Exception"),
        ("42", "Exception"),
        ('{"a": "b"}', "Exception"),
        ('["a"]', "Exception"),
        ('""', "Exception"),
        ('"line\\n"', "Exception"),
        (json.dumps("é"), "Exception"),
        (json.dumps("x" * 100), "x" * 100),
        ('"PermissionError"', "PermissionError"),
        ("null", None),
    ],
)
async def test_a_stored_error_class_is_checked_again(
    aconn: AConn, stored: str, shown: str | None
) -> None:
    row = await add(aconn, f"e-{uuid4()}")
    for kind in ("incremental", "reconcile"):
        await aconn.execute(
            "INSERT INTO sync_runs (source_id, kind, status, started_at, finished_at, counts) "
            "VALUES (%s, %s, 'failed', now(), now(), jsonb_build_object('error_class', %s::jsonb))",
            (row.id, kind, stored),
        )
    found = await one_of(aconn, row.name)
    assert found.last_sync is not None
    assert found.last_reconcile is not None
    recent = await recent_runs(aconn, row.id, 10)
    assert {r.error_class for r in (found.last_sync, found.last_reconcile, *recent)} == {shown}


def test_the_sql_names_no_count_and_no_other_table() -> None:
    """Every string of the module but the docstrings: ``counts`` only for the error class, and none
    of the asset, evidence, coverage, checkpoint and job tables."""
    tree = ast.parse(Path(str(source_overview.__file__)).read_text(encoding="utf-8"))
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and isinstance(node.body[0], ast.Expr)
    }
    text = " ".join(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    )
    assert text.count("FROM sync_runs") == 4
    assert text.count("counts->>'error_class'") == 2
    assert "counts" not in text.replace("counts->>'error_class'", "")
    for table in ("asset", "evidence", "coverage", "checkpoint", "jobs", "collections"):
        assert table not in text
    for word in ("INSERT", "UPDATE", "DELETE"):
        assert word not in text


# --- criterion 10: one snapshot ---------------------------------------------------------------


async def test_a_removal_between_two_queries_does_not_change_the_answer(
    own_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with open_connections(own_database_url, 2) as (reader, remover):
        row = await add(reader, "s", credential_ref="a_token")
        await bind_it(reader, row)
        await seed(reader, row.id, [run("backfill", "succeeded", 1, 2)])
        before = await overview(reader, settings_named=None)
        assert before[0].binding_state is None
        removed: list[bool] = []

        async def remove_first(conn: AConn) -> Any:
            removed.append(await remove(remover, row.id))
            return await secret_bindings.list_bound(conn)

        monkeypatch.setattr(source_overview, "list_bound", remove_first)
        async with reader.transaction():
            await reader.execute(SNAPSHOT)
            assert await overview(reader, settings_named=None) == before
        assert removed == [True]
        monkeypatch.undo()
        assert await overview(reader, settings_named=None) == []


# --- what is read (docs/work/M13-28.md decision 6) ------------------------------------------------


async def test_one_source_by_its_id_and_what_the_caller_makes_of_the_settings(
    own_database_url: str,
) -> None:
    async with open_connections(own_database_url, 1) as (conn,):
        await one_and_all(conn)


async def one_and_all(aconn: AConn) -> None:
    names = ("a", "b", "gone", "unreadable")
    made_of = {
        name: await sources.upsert(
            aconn,
            name=name,
            connector_type="fake",
            config={"token_ref": name, "n": 1},
            schedule="0 * * * *",
        )
        for name in names
    }
    ids = {name: source.id for name, source in made_of.items()}
    await bind_it(aconn, made_of["a"], "a")
    for name in ("a", "gone"):
        await seed(aconn, ids[name], [run("incremental", "succeeded", 1, 2)])
    await remove(aconn, ids["gone"])
    await aconn.execute(
        "UPDATE sources SET config = ('{\"n\": ' || repeat('7', 5000) || '}')::jsonb "
        "WHERE name = 'unreadable'"
    )
    made: list[tuple[Any, ...]] = []

    def derive(*args: Any) -> str:
        made.append(args)
        return f"of {args[1]['token_ref']}"

    listed = {
        each.name: each
        for each in await overview(aconn, settings_named=None, include_removed=True, derive=derive)
    }
    assert made == [("fake", {"token_ref": name, "n": 1}, "0 * * * *", None) for name in ("a", "b")]
    assert {name: each.derived for name, each in listed.items()} == {
        **{"a": "of a", "b": "of b"},
        **{"gone": None, "unreadable": None},
    }
    # The settings of the removed one are not read for the list, and it is not a bad one.
    gone = listed["gone"]
    assert (gone.secret_names, gone.binding_state, gone.unreadable) == ((), "outdated", False)
    for name, source_id in ids.items():
        (one,) = await overview(
            aconn, settings_named=None, include_removed=True, source_id=source_id, derive=derive
        )
        if name == "gone":  # asked for by its id, its settings are read
            assert (one.secret_names, one.binding_state) == (("gone",), "none")
            assert one.derived == "of gone"
        else:
            assert one == listed[name]
    assert await overview(aconn, settings_named=None, source_id=ids["gone"]) == []
    assert await overview(aconn, settings_named=None, source_id=uuid4()) == []

    def failing(*_: Any) -> None:
        raise ValueError("synthetic-canary")

    (one,) = await overview(aconn, settings_named=None, source_id=ids["a"], derive=failing)
    assert (one.unreadable, one.derived, one.binding_state) == (True, None, "outdated")


# --- states (docs/work/M13-20.md decision 7) ------------------------------------------------------


async def test_the_last_runs_of_one_source_are_those_of_the_overview(aconn: AConn) -> None:
    """M12-131: of that source alone, a removed one too."""
    busy, idle = await add(aconn, "busy"), await add(aconn, "idle")
    other = await add(aconn, "other")
    await seed(
        aconn,
        busy.id,
        [
            run("incremental", "succeeded", 1, 2),
            run("backfill", "failed", 3, 4, "Broke"),
            run("reconcile", "running", 5),
        ],
    )
    await seed(aconn, other.id, [run("incremental", "failed", 9, 10, "Other")])
    for source in (busy, idle):
        whole = await one_of(aconn, source.name)
        found = await source_overview.last_runs(aconn, source.id)
        assert found == (whole.last_sync, whole.last_reconcile)
    await remove(aconn, busy.id)
    sync, check = await source_overview.last_runs(aconn, busy.id)
    assert sync == run("backfill", "failed", 3, 4, "Broke")
    assert check == run("reconcile", "running", 5)
    assert await source_overview.last_runs(aconn, uuid4()) == (None, None)


async def test_the_states_are_those_of_the_overview_without_the_settings(aconn: AConn) -> None:
    """Of an unreadable source too, in the same order; and one source by its id."""
    names = ("Draft", "on", "\u00c5land", "off", "gone", "unreadable")
    ids = {name: (await add(aconn, name, enabled=name == "on")).id for name in names}
    for name in ("off", "gone"):
        await seed(aconn, ids[name], [run("incremental", "succeeded", 1, 2)])
    await remove(aconn, ids["gone"])
    await aconn.execute(
        "UPDATE sources SET config = ('{\"n\": ' || repeat('7', 5000) || '}')::jsonb "
        "WHERE name = 'unreadable'"
    )
    for include_removed in (False, True):
        whole = await overview(aconn, settings_named=None, include_removed=include_removed)
        found = await source_overview.states(aconn, include_removed=include_removed)
        assert [astuple(each) for each in found] == [(e.id, e.name, e.state) for e in whole]
        for name, source_id in ids.items():
            one = await source_overview.states(
                aconn, source_id=source_id, include_removed=include_removed
            )
            assert one == [each for each in found if each.name == name]
    assert {each.state for each in found} == {"draft", "on", "off", "removed"}
    assert await source_overview.states(aconn, source_id=uuid4(), include_removed=True) == []
    assert repr(found[0]) == f"<SourceState {found[0].id}>"
    assert "config" not in source_overview._STATES
