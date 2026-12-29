"""What the database refuses by itself (M13-16 criterion 2): every statement here is written by hand
and run as the owner of the table. Real PostgreSQL. Synthetic data.

Mutations of migration 0029, each red: the check of transitions left out of the trigger; one
finished state left out of it; ``= OLD.asked_by`` left out; the time left out; an insert with a
decision let through; one ``NOT NULL`` left out; one column left out of what never changes."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    IntegrityConstraintViolation,
    NotNullViolation,
)
from psycopg.types.json import Jsonb

from tests.core.operator_request_support import (
    ASKER,
    CLOCK,
    CLOCK_PATH,
    DIGEST,
    ENABLE,
    OTHER_DIGEST,
    PERSON,
    RESULT,
    AConn,
    insert,
    one,
    put,
    row,
    rows,
    source,
    update,
)

pytestmark = pytest.mark.anyio

STATES = ("waiting", "queued", "running", "done", "failed", "rejected", "withdrawn")
FINISHED = ("done", "failed", "rejected", "withdrawn")
MOVES = {
    *(("waiting", "queued"), ("waiting", "rejected"), ("waiting", "withdrawn")),
    *(("queued", "running"), ("running", "done"), ("running", "failed")),
}
# The columns that a row of the state has, so that nothing but the move itself is wrong.
FITTING = {
    "waiting": "started_at = NULL, lease_until = NULL, finished_at = NULL, failed_code = NULL",
    "queued": "started_at = NULL, lease_until = NULL, finished_at = NULL, failed_code = NULL",
    "running": "started_at = now(), lease_until = now(), finished_at = NULL, failed_code = NULL",
    "done": "started_at = now(), lease_until = now(), finished_at = now(), failed_code = NULL",
    "failed": "started_at = now(), lease_until = now(), finished_at = now(), failed_code = 'x'",
    "rejected": "started_at = NULL, lease_until = NULL, finished_at = NULL, failed_code = NULL",
    "withdrawn": "started_at = NULL, lease_until = NULL, finished_at = NULL, failed_code = NULL",
}
DECIDED = "decided_by = 'somebody', decided_at = now()"
TRIGGER = IntegrityConstraintViolation


async def refuses(
    conn: AConn, error: type[psycopg.Error], number: int, assignments: str, *values: Any
) -> str | None:
    """The statement is refused with exactly this error, and the row is as it was. The name of the
    constraint, which one refusal of the trigger has too."""
    before = await row(conn, number)
    with pytest.raises(psycopg.Error) as caught:
        async with conn.transaction():
            await update(conn, number, assignments, *values)
    assert type(caught.value) is error, (before["state"], assignments, caught.value)
    assert await row(conn, number) == before
    return caught.value.diag.constraint_name


async def refuses_insert(conn: AConn, error: type[psycopg.Error], **columns: Any) -> None:
    before = await rows(conn, "SELECT count(*) FROM operator_requests")
    with pytest.raises(psycopg.Error) as caught:
        async with conn.transaction():
            await insert(conn, **columns)
    assert type(caught.value) is error, (columns, caught.value)
    assert await rows(conn, "SELECT count(*) FROM operator_requests") == before


@pytest.mark.parametrize("before", STATES)
async def test_every_pair_of_states(requests_conn: AConn, before: str) -> None:
    conn = requests_conn
    for after in STATES:
        if after == before:
            continue
        for needs_person in (True, False):
            if not needs_person and before in ("waiting", "rejected", "withdrawn"):
                continue
            number = await put(conn, before, needs_person=needs_person)
            move = f"state = '{after}', {FITTING[after]}"
            if (before, after) not in MOVES:
                for more in ("", f", {DECIDED}", ", decided_by = NULL, decided_at = NULL"):
                    await refuses(conn, TRIGGER, number, move + more)
                continue
            if before == "waiting" and after != "withdrawn":
                move += f", {DECIDED}"
            await update(conn, number, move)
            assert (await row(conn, number))["state"] == after


@pytest.mark.parametrize("state", FINISHED)
async def test_nothing_of_a_finished_row_changes(requests_conn: AConn, state: str) -> None:
    conn = requests_conn
    number = await put(conn, state, source_id=await source(conn))
    stored = await row(conn, number)
    changes = {
        **ASKED,
        "state": "'queued'",
        "decided_by": "'somebody'",
        "decided_at": "now() - interval '1 hour'",
        "started_at": "now() - interval '1 hour'",
        "lease_until": "now() + interval '1 hour'",
        "finished_at": "now() - interval '1 hour'",
        "result": """'{"a": 1}'""",
        "failed_code": "'other'",
    }
    assert changes.keys() == stored.keys()
    for column, value in changes.items():
        await refuses(conn, TRIGGER, number, f"{column} = {value}")
        if stored[column] is not None and column != "number":
            await refuses(conn, TRIGGER, number, f"{column} = NULL")


# Another value for each column of what was asked.
ASKED = {
    "number": "DEFAULT",
    "channel": "'console'",
    "asked_by": "'somebody'",
    "asked_at": "asked_at - interval '1 second'",
    "expires_at": "expires_at + interval '1 second'",
    "steps": """'[{"action": "purge"}]'""",
    "source_id": "(SELECT id FROM sources WHERE id <> source_id LIMIT 1)",
    "settings_digest": f"'{OTHER_DIGEST}'",
    "needs_person": "NOT needs_person",
    "performer": "'runner'",
}


@pytest.mark.parametrize("state", ["waiting", "queued", "running"])
async def test_what_was_asked_never_changes(requests_conn: AConn, state: str) -> None:
    conn = requests_conn
    first = await source(conn)
    await source(conn)
    steps = [{"action": "test", "sample": 5, "timeout_seconds": 120}]
    for needs_person in (True, False):
        number = await put(conn, state, needs_person=needs_person, source_id=first, steps=steps)
        stored = await row(conn, number)
        for column, value in ASKED.items():
            await refuses(conn, TRIGGER, number, f"{column} = {value}")
            if column != "number":
                await refuses(conn, TRIGGER, number, f"{column} = NULL")
        # 5 and 5.0 are one value as jsonb, and two settings.
        await refuses(conn, TRIGGER, number, "steps = %s", Jsonb([{**steps[0], "sample": 5.0}]))
        await update(conn, number, "steps = steps, asked_by = asked_by")
        assert await row(conn, number) == stored


async def test_a_confirmation_needs_somebody_else_in_time(requests_conn: AConn) -> None:
    conn = requests_conn
    number = await put(conn, "waiting")
    for by in ("NULL", f"'{ASKER}'"):
        change = f"state = 'queued', decided_by = {by}, decided_at = now()"
        assert await refuses(conn, TRIGGER, number, change) is None
    await refuses(conn, TRIGGER, number, "state = 'queued', decided_at = now()")
    await refuses(conn, TRIGGER, number, "state = 'queued'")
    for by in ("Somebody", "some body", f"{ASKER}\n", f" {ASKER}", ""):  # no name of an identity
        await refuses(
            conn,
            CheckViolation,
            number,
            "state = 'queued', decided_by = %s, decided_at = now()",
            by,
        )
    await refuses(conn, CheckViolation, number, "state = 'queued', decided_by = 'somebody'")
    await update(conn, number, f"state = 'queued', {DECIDED}")

    # In time when the transaction began, and over now: the time is that of the statement.
    over = await insert(conn, left="1 microsecond")
    too_late = "operator_requests_in_time"
    assert await refuses(conn, TRIGGER, over, f"state = 'queued', {DECIDED}") == too_late
    late = await put(conn, "expired")
    assert await refuses(conn, TRIGGER, late, f"state = 'queued', {DECIDED}") == too_late
    await refuses(conn, TRIGGER, late, "state = 'rejected'")
    await update(conn, late, f"state = 'rejected', {DECIDED}")


async def test_no_time_makes_a_request_last_for_ever(requests_conn: AConn) -> None:
    conn = requests_conn
    await insert(conn, asked="1 hour", left="23 hours")
    await refuses_insert(conn, CheckViolation, asked="1 hour", left="23 hours 1 second")
    for asked in ("-1 hour", "-1 second"):  # after now
        await refuses_insert(conn, TRIGGER, asked=asked)
    number = await put(conn, "waiting")
    for to in ("queued", "rejected"):
        for when in ("infinity", "2100-01-01"):
            change = "state = %s, decided_by = 'somebody', decided_at = %s"
            assert await refuses(conn, TRIGGER, number, change, to, when) is None


async def test_nobody_puts_another_clock_before_that_of_the_trigger(requests_conn: AConn) -> None:
    conn = requests_conn
    late = await put(conn, "expired")
    await conn.execute(CLOCK)
    await conn.execute("UPDATE moved.ahead SET by = '-25 hours'")
    await conn.execute(f"SET LOCAL search_path = {CLOCK_PATH}")
    assert await one(conn, "SELECT clock_timestamp() < now()")
    await refuses(conn, TRIGGER, late, f"state = 'queued', {DECIDED}")
    paths = await rows(
        conn,
        "SELECT proname, proconfig FROM pg_proc WHERE proname IN "
        "('operator_requests_guard', 'sources_refuse_unconfirmed') ORDER BY proname",
    )
    assert [config for _, config in paths] == [["search_path=pg_catalog, pg_temp"]] * 2


async def test_the_decision_changes_in_these_two_moves_alone(requests_conn: AConn) -> None:
    conn = requests_conn
    for state in ("waiting", "queued", "running"):
        for needs_person in (True, False):
            number = await put(conn, state, needs_person=needs_person)
            await refuses(conn, TRIGGER, number, DECIDED)
            await refuses(conn, TRIGGER, number, "decided_by = 'somebody'")
            await refuses(conn, TRIGGER, number, "decided_at = now() - interval '1 hour'")
            if state != "waiting" and needs_person:
                await refuses(conn, TRIGGER, number, "decided_by = NULL, decided_at = NULL")
    for state, move in (
        ("waiting", "state = 'withdrawn'"),
        ("queued", "state = 'running', started_at = now(), lease_until = now()"),
        ("running", "state = 'done', finished_at = now()"),
    ):
        number = await put(conn, state, needs_person=state == "waiting")
        await refuses(conn, TRIGGER, number, f"{move}, {DECIDED}")
        await update(conn, number, move)


async def test_an_insert_in_another_state_or_with_a_decision(requests_conn: AConn) -> None:
    conn = requests_conn
    for needs_person, own in ((True, "waiting"), (False, "queued")):
        for state in (*STATES, "expired", None):
            if state != own:
                await refuses_insert(conn, TRIGGER, needs_person=needs_person, state=state)
        now = "2026-12-25T00:00:00Z"
        work: dict[str, Any] = {
            **{"decided_by": PERSON, "decided_at": now, "started_at": now, "lease_until": now},
            **{"finished_at": now, "result": Jsonb(RESULT), "failed_code": "x"},
        }
        for column, value in work.items():
            await refuses_insert(conn, TRIGGER, **{"needs_person": needs_person, column: value})
        decided: dict[str, Any] = {"decided_by": PERSON, "decided_at": now}
        await refuses_insert(conn, TRIGGER, needs_person=needs_person, **decided)
        # A finished one at once, with all that it would have.
        del work["failed_code"]
        await refuses_insert(conn, TRIGGER, needs_person=needs_person, state="done", **work)


async def test_the_columns_that_always_have_a_value(requests_conn: AConn) -> None:
    conn = requests_conn
    never_null = {
        *("number", "channel", "asked_by", "asked_at", "expires_at", "steps", "needs_person"),
        *("performer", "state"),
    }
    assert {
        name
        for (name,) in await rows(
            conn,
            "SELECT column_name FROM information_schema.columns WHERE table_name = "
            "'operator_requests' AND is_nullable = 'NO'",
        )
    } == never_null
    for column in ("channel", "asked_by", "steps", "performer"):
        await refuses_insert(conn, NotNullViolation, **{column: None})
    await refuses_insert(conn, NotNullViolation, needs_person=None, state="queued")
    await refuses_insert(conn, NotNullViolation, asked=None)  # NULL in both times
    await refuses_insert(conn, NotNullViolation, left=None)
    await refuses_insert(conn, TRIGGER, state=None)


async def test_values_that_are_not_on_a_list(requests_conn: AConn) -> None:
    conn = requests_conn
    one_source = await source(conn)
    others: dict[str, list[Any]] = {
        "channel": ["", "MCP", "api"],
        "performer": ["", "api", "purge"],
        "asked_by": ["", "Operator", "a b", "a" * 33, "2a"],
        "steps": [[], [ENABLE] * 5, {"action": "enable"}, "enable", 1],
    }
    for column, values in others.items():
        for value in values:
            await refuses_insert(conn, CheckViolation, **{column: value})
    for digest in ("", "ab", DIGEST.upper(), DIGEST + "0", DIGEST + "\n", "g" * 64):
        await refuses_insert(conn, CheckViolation, source_id=one_source, settings_digest=digest)
    await refuses_insert(conn, CheckViolation, asked="0 hours", left="0 hours")
    await refuses_insert(
        conn, ForeignKeyViolation, source_id="7f0c1f0e-6f0a-4f5b-9a55-0d5f5a0f3c21"
    )
    number = await put(conn, "waiting")
    for state in ("", "expired", "Queued"):
        await refuses(conn, TRIGGER, number, "state = %s", state)
    await refuses(conn, TRIGGER, number, "state = NULL")


async def test_a_source_and_a_digest_belong_together(requests_conn: AConn) -> None:
    conn = requests_conn
    one_source = await source(conn)
    await refuses_insert(conn, CheckViolation, settings_digest=DIGEST)  # without a source
    unbound: tuple[list[Any], ...] = (
        *([ENABLE], [{"action": "test"}], [{"action": "edit"}], [{"action": "removed"}]),
        *([{}], [{"action": None}], ["remove"], [["remove"]], [None]),
        *([{"action": "remove"}, ENABLE], [ENABLE, {"action": "reindex"}]),
        [{"action": "reindex"}, None],
    )
    for steps in unbound:
        await refuses_insert(
            conn, CheckViolation, source_id=one_source, settings_digest=None, steps=steps
        )
    for action in ("remove", "reindex"):
        for digest in (None, DIGEST):
            await insert(
                conn, source_id=one_source, settings_digest=digest, steps=[{"action": action}]
            )


async def test_the_columns_of_each_state(requests_conn: AConn) -> None:
    """A row says no more and no less than its state."""
    conn = requests_conn
    for state in ("waiting", "queued", "running"):
        for change in (
            *("finished_at = now()", "failed_code = 'x'", """result = '{"a": 1}'"""),
            "started_at = NULL" if state == "running" else "started_at = now()",
            "lease_until = NULL" if state == "running" else "lease_until = now()",
        ):
            await refuses(conn, CheckViolation, await put(conn, state), change)
    running = await put(conn, "running")
    for change in (
        *("state = 'done'", "state = 'failed', finished_at = now()"),
        "state = 'done', finished_at = now(), failed_code = 'x'",
        "state = 'failed', failed_code = 'x'",
    ):
        await refuses(conn, CheckViolation, running, change)
    for code in ("", "A", "a-b", "a" * 65, "a\n"):
        change = "state = 'failed', finished_at = now(), failed_code = %s"
        await refuses(conn, CheckViolation, running, change, code)
    results: tuple[Any, ...] = ([], "x", None)
    for result in results:
        change = "state = 'done', finished_at = now(), result = %s"
        await refuses(conn, CheckViolation, running, change, Jsonb(result))


async def test_the_bounds_in_bytes(requests_conn: AConn) -> None:
    """Of the text that the database gives back, which is longer than what came: 1e308 has 309
    digits there."""
    conn = requests_conn
    empty = len('[{"action": "edit", "settings": ""}]')

    def steps(length: int) -> list[dict[str, Any]]:
        return [{"action": "edit", "settings": "x" * (length - empty)}]

    await insert(conn, steps=steps(262_144))
    await refuses_insert(conn, CheckViolation, steps=steps(262_145))
    await refuses_insert(conn, CheckViolation, steps=[{"action": "edit", "n": [1e308] * 900}])
    number = await put(conn, "running")
    change = "state = 'done', finished_at = now(), result = %s"
    frame = len('{"a": ""}')
    await refuses(conn, CheckViolation, number, change, Jsonb({"a": "x" * (65_537 - frame)}))
    await update(conn, number, change, Jsonb({"a": "x" * (65_536 - frame)}))


async def test_the_mark_of_a_source_never_comes_back(requests_conn: AConn) -> None:
    conn = requests_conn
    ((marked,),) = await rows(
        conn,
        "INSERT INTO sources (name, connector_type, enabled, unconfirmed) "
        "VALUES ('marked', 'web', false, true) RETURNING id",
    )
    plain = await source(conn)
    statement = b"UPDATE sources SET unconfirmed = %s, updated_at = now() WHERE id = %s"

    async def refused(value: bool | None, each: Any, error: type[psycopg.Error]) -> None:
        with pytest.raises(error) as caught:
            async with conn.transaction():
                await conn.execute(statement, (value, each))
        assert type(caught.value) is error

    await refused(True, plain, TRIGGER)
    await refused(None, plain, NotNullViolation)
    await refused(None, marked, NotNullViolation)
    await conn.execute(statement, (True, marked))  # no change
    await conn.execute(statement, (False, marked))
    await refused(True, marked, TRIGGER)
    upsert = (
        b"INSERT INTO sources (name, connector_type, unconfirmed) VALUES ('marked', 'web', true) "
        b"ON CONFLICT (name) DO UPDATE SET unconfirmed = EXCLUDED.unconfirmed"
    )
    with pytest.raises(IntegrityConstraintViolation):
        async with conn.transaction():
            await conn.execute(upsert)
    assert await rows(conn, "SELECT DISTINCT unconfirmed FROM sources") == [(False,)]
