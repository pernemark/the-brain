"""Asking, the states, the lists and the bounds of operator requests (M13-16 criteria 1, 3, 5 and
6). Real PostgreSQL. A time is moved by a row that was made with old times. Synthetic data.

Mutations: the caller's word for ``needs_person``; ``confirm`` without ``shown``, without the state
and without the time; a ``queued`` row that is too old taken; a lost row taken again or extended;
the oldest taken first, whether confirmed or not; the stored state used for the filter, and the
filter after ``limit``; ``expires_at`` left out of the count of 20 and of that for a source; the
bound without a person left out, and a lost row counted by it; the hour left out; each performer
allowed to take, extend or end another's."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.errors import IntegrityConstraintViolation

from brain.core import operator_requests as requests
from brain.core.operator_request_bounds import MAX_PER_HOUR, MAX_WAITING
from brain.core.operator_request_row import moved
from brain.core.operator_requests import OperatorRequestError, Refused
from tests.core.operator_request_support import (
    ASKER,
    CLOCK,
    CLOCK_PATH,
    DIGEST,
    ENABLE,
    OTHER_DIGEST,
    PERSON,
    RESULT,
    STORED,
    TEST,
    AConn,
    everything,
    insert,
    one,
    put,
    row,
    source,
    update,
)

pytestmark = pytest.mark.anyio

SHOWN = {**{state: state for state in STORED}, "too old": "expired"}
REINDEX = {"action": "reindex"}


async def ask(conn: AConn, *steps: Any, source_id: UUID | None = None, **changed: Any) -> int:
    """``ask`` over MCP for steps; the number."""
    given = {
        **{"channel": "mcp", "asked_by": ASKER, "steps": list(steps), "source_id": source_id},
        **{"settings_digest": None if source_id is None else DIGEST, "unconfirmed": False},
        **changed,
    }
    return (await requests.ask(conn, **given)).number


async def refusal(conn: AConn, *steps: Any, **changed: Any) -> tuple[str, int | None, int | None]:
    before = await everything(conn)
    with pytest.raises(Refused) as caught:
        await ask(conn, *steps, **changed)
    assert await everything(conn) == before
    return caught.value.code, caught.value.number, caught.value.retry_after


INVALID = ("invalid", None, None)


async def test_what_ask_stores(requests_conn: AConn) -> None:
    conn = requests_conn
    one_source = await source(conn)
    made = await requests.ask(
        conn,
        channel="mcp",
        asked_by=ASKER,
        steps=[{"action": "test", "sample": 3}, ENABLE],
        source_id=one_source,
        settings_digest=DIGEST,
        unconfirmed=False,
    )
    stored = await requests.get(conn, made.number)
    assert stored is not None
    assert stored.steps == [{"action": "test", "sample": 3, "timeout_seconds": 120}, ENABLE]
    for each in (made, stored):
        assert (each.state, each.needs_person, each.performer) == ("waiting", True, "console")
        assert (each.channel, each.asked_by, each.source_id) == ("mcp", ASKER, one_source)
        assert (each.settings_digest, each.actions) == (DIGEST, ["test", "enable"])
        assert each.expires_at == each.asked_at + requests.QUEUED_FOR
        assert (each.decided_by, each.decided_at, each.started_at) == (None, None, None)
        assert (each.lease_until, each.finished_at, each.failed_code) == (None, None, None)
    assert stored.result is None
    assert await requests.get(conn, made.number + 1) is None


@pytest.mark.parametrize(
    ("steps", "channel", "unconfirmed", "state", "performer"),
    [
        ([TEST], "mcp", False, "queued", "console"),
        ([TEST], "mcp", True, "waiting", "console"),
        ([TEST], "console", True, "queued", "console"),
        ([TEST, ENABLE], "mcp", False, "waiting", "console"),
        ([TEST, ENABLE], "console", False, "queued", "console"),
        ([REINDEX], "mcp", None, "queued", "worker"),
        ([{"action": "remove"}], "mcp", None, "waiting", "console"),
    ],
)
async def test_the_first_state(
    requests_conn: AConn,
    steps: list[Any],
    channel: str,
    unconfirmed: bool | None,
    state: str,
    performer: str,
) -> None:
    conn = requests_conn
    number = await ask(
        conn, *steps, channel=channel, unconfirmed=unconfirmed, source_id=await source(conn)
    )
    stored = await row(conn, number)
    assert (stored["state"], stored["performer"]) == (state, performer)
    assert stored["needs_person"] is (state == "waiting")


async def test_ask_stores_nothing_that_the_table_or_the_policy_refuses(
    requests_conn: AConn,
) -> None:
    conn = requests_conn
    one_source = await source(conn)
    edit: dict[str, Any] = {"action": "edit", "settings": {}}
    edit |= {"schedule": None, "reconcile_schedule": None}
    asked: list[tuple[list[Any], dict[str, Any]]] = [
        ([], {}),
        ([ENABLE] * 5, {}),
        ([{"action": "confirm"}], {}),
        ([ENABLE, TEST], {}),
        ([{**ENABLE, "needs_person": False}], {}),
        ([edit], {"unconfirmed": True}),
        ([TEST], {"unconfirmed": None}),
        ([ENABLE], {"channel": "api"}),
        ([ENABLE], {"settings_digest": None}),
        ([ENABLE], {"settings_digest": "ab"}),
        ([ENABLE], {"source_id": uuid4()}),  # there is none
        ([ENABLE], {"source_id": None, "settings_digest": None}),
        ([{"action": "purge"}], {}),  # is about no source, so it may not name one
        ([{"action": "check_index"}], {}),
        ([{**edit, "settings": {"a": "x" * (256 * 1024)}}], {}),
        ([{**edit, "settings": {"a": [1e308] * 900}}], {}),  # longer in the database
        ([{**edit, "settings": {"a": 10**5000}}], {}),
    ]
    for steps, changed in asked:
        assert await refusal(conn, *steps, **{"source_id": one_source, **changed}) == INVALID
    for depth in (900, 20_000):  # what can be read again, and what is too deep to be written
        settings: dict[str, Any] = {}
        for _ in range(depth):
            settings = {"a": settings}
        deep = {**edit, "settings": settings}
        if depth > 900:
            assert await refusal(conn, deep, source_id=one_source) == INVALID
            continue
        stored = await requests.get(conn, await ask(conn, deep, source_id=one_source))
        assert stored is not None
        assert stored.steps == [deep]


async def test_a_transaction_that_does_not_see_the_last_change(
    migrated_database_url: str,
) -> None:
    async with await AConn.connect(migrated_database_url, autocommit=True) as conn:
        with pytest.raises(OperatorRequestError):
            await ask(conn, {"action": "check_index"})
        await conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(OperatorRequestError):
            await ask(conn, {"action": "check_index"})
        for act in (
            requests.confirm(conn, 1, PERSON, None),
            requests.start(conn, 1, "console"),
            requests.finish(conn, 1, "console", {}),
        ):
            with pytest.raises(OperatorRequestError):
                await act
        await conn.execute("ROLLBACK")
        assert await everything(conn) == []


# --- the states --------------------------------------------------------------------------------

Move = Callable[[AConn, int], Awaitable[object]]
MOVES: dict[str, tuple[Move, str, str | None]] = {
    # the function, the stored state it leads to, and how the row's columns say who did it
    "confirm": (lambda c, n: requests.confirm(c, n, PERSON, None), "queued", PERSON),
    "reject": (lambda c, n: requests.reject(c, n, PERSON), "rejected", PERSON),
    "withdraw": (lambda c, n: requests.withdraw(c, n, ASKER), "withdrawn", None),
    "start": (lambda c, n: requests.start(c, n, "console"), "running", None),
    "take": (lambda c, n: requests.take(c, "console"), "running", None),
    "extend": (lambda c, n: requests.extend(c, n, "console"), "running", None),
    "finish": (lambda c, n: requests.finish(c, n, "console", RESULT), "done", None),
    "fail": (lambda c, n: requests.fail(c, n, "console", "busy", RESULT), "failed", None),
}
# Which shown state each function moves (decision 5). `expired` and `too old` are never moved.
MOVED = {
    **{"confirm": {"waiting"}, "reject": {"waiting"}, "withdraw": {"waiting"}},
    **{"start": {"queued"}, "take": {"queued"}, "extend": {"running"}},
    **{"finish": {"running", "lost"}, "fail": {"running", "lost"}},
}


@pytest.mark.parametrize("name", MOVES)
async def test_every_function_and_every_state(requests_conn: AConn, name: str) -> None:
    conn = requests_conn
    move, state, by = MOVES[name]
    for before in STORED:
        for needs_person in (True, False):
            async with conn.transaction(force_rollback=True):
                number = await put(conn, before, needs_person=needs_person)
                stored = await row(conn, number)
                done = await move(conn, number)
                after = await row(conn, number)
                if before not in MOVED[name]:
                    assert not done, before
                    assert after == stored
                    continue
                assert done, before
                assert after["state"] == state
                assert by is None or (after["decided_by"], bool(after["decided_at"])) == (by, True)
                if name in ("start", "take"):
                    assert isinstance(done, requests.Request)
                    assert (done.number, done.state, done.steps) == (number, "running", [ENABLE])
                if name in ("finish", "fail"):
                    code = "busy" if name == "fail" else None
                    assert (after["result"], after["failed_code"]) == (RESULT, code)
                    assert not await move(conn, number)  # once


async def test_who_and_what_was_shown(requests_conn: AConn) -> None:
    conn = requests_conn
    bound = await put(conn, "waiting", source_id=await source(conn))
    free = await put(conn, "waiting")
    for number, by, shown in (
        (bound, PERSON, OTHER_DIGEST),
        *((bound, PERSON, None), (bound, PERSON, ""), (bound, ASKER, DIGEST)),
        *((free, PERSON, DIGEST), (free, PERSON, ""), (free, ASKER, None)),
        (free + 1, PERSON, None),
    ):
        assert not await requests.confirm(conn, number, by, shown)
    assert not await requests.withdraw(conn, free, PERSON)  # not theirs
    for number, shown in ((bound, DIGEST), (free, None)):
        assert (await row(conn, number))["state"] == "waiting"
        assert await requests.confirm(conn, number, PERSON, shown)
        assert (await row(conn, number))["decided_by"] == PERSON


NO_NAMES = ("", "Operator", f"{PERSON}\n", "a" * 33, "a\x00b")


@pytest.mark.parametrize("name", NO_NAMES)
async def test_whoever_is_no_name_of_an_identity(
    requests_conn: AConn, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mistake of the platform, said before the database sees it: its log would have the row."""
    conn = requests_conn
    number = await put(conn, "waiting")
    before = await everything(conn)
    monkeypatch.setattr(conn, "execute", None)
    with pytest.raises(OperatorRequestError):
        await ask(conn, ENABLE, asked_by=name)
    with pytest.raises(OperatorRequestError):
        await requests.confirm(conn, number, name, None)
    for decide in (requests.reject, requests.withdraw):
        with pytest.raises(OperatorRequestError):
            await decide(conn, number, name)
    monkeypatch.undo()
    assert await everything(conn) == before


async def test_a_time_that_ends_after_the_guard_has_looked(requests_conn: AConn) -> None:
    """The guard has a clock here that is behind that of the trigger."""
    conn = requests_conn
    number = await put(conn, "expired")
    before = await row(conn, number)
    await conn.execute(CLOCK)
    await conn.execute("UPDATE moved.ahead SET by = '-1 hour'")
    await conn.execute(f"SET LOCAL search_path = {CLOCK_PATH}")
    assert await requests.confirm(conn, number, PERSON, None) is False
    assert await row(conn, number) == before  # and the transaction goes on
    assert await requests.reject(conn, number, PERSON)  # the guard let it through


async def test_what_else_the_trigger_refuses_is_an_error(requests_conn: AConn) -> None:
    conn = requests_conn
    number = await put(conn, "done")
    before = await row(conn, number)
    with pytest.raises(IntegrityConstraintViolation) as caught:
        await moved(conn, "state = 'queued' WHERE number = %(number)s", {"number": number})
    assert "DETAIL" not in str(caught.value)
    assert await row(conn, number) == before


async def test_a_performer_has_its_own_alone(requests_conn: AConn) -> None:
    conn = requests_conn
    for own in ("console", "worker", "runner"):
        for other in {"console", "worker", "runner"} - {own}:
            queued = await put(conn, "queued", performer=own)
            assert not await requests.start(conn, queued, other)
            running = await put(conn, "running", performer=own)
            stored = await row(conn, running)
            assert not await requests.extend(conn, running, other)
            assert not await requests.finish(conn, running, other, RESULT)
            assert not await requests.fail(conn, running, other, "busy", None)
            assert await row(conn, running) == stored
            assert await requests.take(conn, other) is None
            assert await requests.confirmed_queued(conn, own)
            assert not await requests.confirmed_queued(conn, other)
            taken = await requests.take(conn, own)
            assert taken is not None
            assert taken.number == queued


async def test_the_lease(requests_conn: AConn) -> None:
    """Five minutes from the moment itself, not from the beginning of the transaction."""
    conn = requests_conn
    number = await put(conn, "queued")
    left = "SELECT lease_until > now() + interval '5 minutes' AND lease_until <= "
    left += "clock_timestamp() + interval '5 minutes' FROM operator_requests WHERE number = %s"
    assert await requests.start(conn, number, "console") is not None
    assert await one(conn, left, number)
    await update(conn, number, "lease_until = now() + interval '1 minute'")
    assert await requests.extend(conn, number, "console")
    assert await one(conn, left, number)
    decided = "SELECT decided_at = now() FROM operator_requests WHERE number = %s"
    waiting = await put(conn, "waiting")
    assert await requests.confirm(conn, waiting, PERSON, None)
    assert await one(conn, decided, waiting)  # as `updated_at` of a source


async def test_which_one_is_taken(requests_conn: AConn) -> None:
    conn = requests_conn
    states = [("too old", True), ("queued", False), ("too old", False), ("queued", False)]
    states += [("lost", True), ("queued", True), ("waiting", True), ("queued", True)]
    numbers = [await put(conn, state, needs_person=person) for state, person in states]
    taken = [await requests.take(conn, "console") for _ in range(5)]
    assert [None if each is None else each.number for each in taken] == [
        *(numbers[5], numbers[7], numbers[1], numbers[3]),
        None,
    ]


async def test_an_end_that_cannot_be_stored(requests_conn: AConn) -> None:
    conn = requests_conn
    number = await put(conn, "running")
    stored = await row(conn, number)
    for result in (
        *({"a": "x" * 65_536}, {"a": [1e308] * 300}, {"a": "\x00"}, {"a": "\ud800"}),
        *({"a": float("nan")}, {"a": object()}),
    ):
        with pytest.raises(OperatorRequestError):
            await requests.finish(conn, number, "console", result)
        with pytest.raises(OperatorRequestError):
            await requests.fail(conn, number, "console", "busy", result)
    for code in ("", "Busy", "a" * 65, "a-b", "a\n"):
        with pytest.raises(OperatorRequestError):
            await requests.fail(conn, number, "console", code, None)
    assert await row(conn, number) == stored  # and the transaction goes on
    assert await requests.fail(conn, number, "console", "a" * 64, None)


# --- the lists ---------------------------------------------------------------------------------


async def test_the_lists(requests_conn: AConn) -> None:
    """Rows of every state in turns, so that a filter after the reading, or of the stored state,
    would leave gaps or give others."""
    conn = requests_conn
    numbers: dict[str, list[int]] = {state: [] for state in STORED}
    for turn in range(5):
        for state in STORED:
            numbers[state].append(await put(conn, state, needs_person=turn % 2 == 0))
    by_shown: dict[str, set[int]] = {}
    for state, those in numbers.items():
        by_shown.setdefault(SHOWN[state], set()).update(those)
        for number in those:
            found = await requests.get(conn, number)
            assert found is not None
            assert found.state == SHOWN[state]
    assert by_shown.keys() == set(requests.SHOWN_STATES)

    async def pages(states: list[str] | None, limit: int) -> list[int]:
        read: list[int] = []
        before = None
        while page := await requests.list_requests(conn, states, before, limit):
            assert len(page) <= limit
            assert before is None or page[0].number < before  # so it ends
            assert states is None or {line.state for line in page} <= set(states)
            read += [line.number for line in page]
            before = read[-1]
        return read

    every = set().union(*by_shown.values())
    for states, expected in (
        *(([state], those) for state, those in by_shown.items()),
        (
            ["waiting", "lost", "expired"],
            by_shown["waiting"] | by_shown["lost"] | by_shown["expired"],
        ),
        *((None, every), (list(by_shown), every), ([], set())),
    ):
        for limit in (1, 3, 100):
            assert await pages(states, limit) == sorted(expected, reverse=True), states
    assert await requests.count_waiting(conn) == 5
    line = (await requests.list_requests(conn, None, None, 1))[0]
    assert not hasattr(line, "steps")
    assert line.actions == ["enable"]
    for states, limit in (
        (["too old"], 1),
        (["finished"], 1),
        (None, 0),
        (None, 101),
        (None, True),
    ):
        with pytest.raises(ValueError, match=r"state|limit"):
            await requests.list_requests(conn, states, None, limit)


async def test_what_counts_as_waiting_and_as_queued(requests_conn: AConn) -> None:
    conn = requests_conn
    await put(conn, "expired")
    await put(conn, "too old")
    await put(conn, "queued", needs_person=False)
    assert await requests.count_waiting(conn) == 0
    assert not await requests.confirmed_queued(conn, "console")
    await put(conn, "waiting")
    confirmed = await put(conn, "queued")
    assert await requests.count_waiting(conn) == 1
    assert await requests.confirmed_queued(conn, "console")
    found = await requests.get(conn, confirmed)
    assert found is not None
    assert found.decided_at is not None
    assert found.queued_until == found.decided_at + requests.QUEUED_FOR


# --- the bounds --------------------------------------------------------------------------------


async def old(conn: AConn, state: str, count: int = 1, **columns: Any) -> list[int]:
    """Rows that do not count for the hour."""
    columns["asked"] = "25 hours" if state in ("expired", "too old") else "2 hours"
    return [await put(conn, state, **columns) for _ in range(count)]


async def test_twenty_wait_for_a_person(requests_conn: AConn) -> None:
    conn = requests_conn
    await old(conn, "expired", 3)
    numbers = await old(conn, "waiting", MAX_WAITING - 1)
    last = await ask(conn, {"action": "purge"})
    assert await refusal(conn, {"action": "purge"}) == ("too_many_requests", None, None)
    assert await refusal(conn, ENABLE, source_id=await source(conn)) == (
        *("too_many_requests", None),
        None,
    )
    assert await ask(conn, {"action": "count_purge"})  # needs nobody
    assert await ask(conn, {"action": "purge"}, channel="console")
    assert await requests.reject(conn, numbers[0], PERSON)
    assert await ask(conn, {"action": "purge"})
    assert await refusal(conn, {"action": "purge"}) == ("too_many_requests", None, None)
    assert await requests.confirm(conn, last, PERSON, None)
    assert await ask(conn, {"action": "purge"})


async def test_twenty_that_have_expired_leave_room(requests_conn: AConn) -> None:
    conn = requests_conn
    await old(conn, "expired", MAX_WAITING)
    assert await ask(conn, {"action": "purge"})


async def test_one_waits_for_each_source(requests_conn: AConn) -> None:
    conn = requests_conn
    first, second = await source(conn), await source(conn)
    await old(conn, "expired", source_id=first)
    number = await ask(conn, ENABLE, source_id=first)
    for steps in ([ENABLE], [TEST, ENABLE], [{"action": "remove"}]):
        assert await refusal(conn, *steps, source_id=first) == ("already_waiting", number, None)
    assert await ask(conn, ENABLE, source_id=second)
    tested = await ask(conn, TEST, source_id=first)  # needs nobody
    assert await refusal(conn, TEST, source_id=first) == ("already_waiting", tested, None)
    assert await requests.withdraw(conn, number, ASKER)
    assert await ask(conn, ENABLE, source_id=first)


@pytest.mark.parametrize(
    ("step", "has_source", "performer"),
    [
        (REINDEX, True, "worker"),
        (TEST, True, "console"),
        ({"action": "check_index"}, False, "worker"),
    ],
)
async def test_one_without_a_person_for_each_action_and_source(
    requests_conn: AConn, step: dict[str, Any], has_source: bool, performer: str
) -> None:
    conn = requests_conn
    one_source = await source(conn) if has_source else None
    columns: dict[str, Any] = {"steps": [step], "source_id": one_source, "performer": performer}
    for state in ("too old", "lost", "done", "failed"):
        await old(conn, state, needs_person=False, **columns)
    await old(conn, "queued", needs_person=False, **{**columns, "channel": "console"})
    if has_source:
        await old(conn, "queued", **columns)  # confirmed: another kind
        await old(
            conn, "queued", needs_person=False, **{**columns, "source_id": await source(conn)}
        )
    await old(conn, "queued", needs_person=False, **{**columns, "steps": [{"action": "other"}]})
    number = await ask(conn, step, source_id=one_source)
    taken = ("already_waiting", number, None)
    assert await refusal(conn, step, source_id=one_source) == taken
    assert await requests.start(conn, number, performer) is not None
    assert await refusal(conn, step, source_id=one_source) == taken
    assert await requests.finish(conn, number, performer, RESULT)
    again = await ask(conn, step, source_id=one_source)
    assert await requests.start(conn, again, performer) is not None
    await update(conn, again, "lease_until = now() - interval '1 second'")  # lost
    assert await ask(conn, step, source_id=one_source)


async def test_thirty_in_an_hour_whatever_became_of_them(requests_conn: AConn) -> None:
    conn = requests_conn
    await put(conn, "withdrawn", asked="1 hour 1 second")
    await put(conn, "done", needs_person=False, channel="console")
    # Asked 59 minutes ago, then one a minute.
    for minutes in range(59, 59 - MAX_PER_HOUR + 1, -1):
        await put(conn, "withdrawn", asked=f"{minutes} minutes")
    number = await ask(conn, {"action": "purge"})
    assert await requests.withdraw(conn, number, ASKER)
    for step in ({"action": "purge"}, {"action": "count_purge"}):
        code, other, retry_after = await refusal(conn, step)
        assert (code, other) == ("too_many_requests", None)
        assert retry_after is not None
        assert 1 <= retry_after <= 60  # until the oldest of the thirty is an hour old
    assert await ask(conn, {"action": "purge"}, channel="console")


async def test_the_thirty_first_after_the_hour(requests_conn: AConn) -> None:
    conn = requests_conn
    await put(conn, "withdrawn", asked="1 hour 1 second")
    for _ in range(MAX_PER_HOUR - 1):
        await put(conn, "withdrawn")
    assert await ask(conn, {"action": "purge"})


# --- quiet -------------------------------------------------------------------------------------


async def test_a_canary_is_in_no_record_and_no_repr(
    requests_conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    conn = requests_conn
    canary = "canary-51c9"
    one_source = await source(conn)
    edit = {"action": "edit", "schedule": None, "reconcile_schedule": None}
    said: list[object] = []
    with caplog.at_level(logging.DEBUG):
        good = {**edit, "settings": {"base_url": canary}}
        number = await ask(conn, good, source_id=one_source)
        said += [
            await requests.get(conn, number),
            *await requests.list_requests(conn, None, None, 9),
        ]
        assert await requests.confirm(conn, number, PERSON, DIGEST)
        said.append(await requests.take(conn, "console"))
        for settings in ({"a": canary, "b": [1e308] * 900}, {"a": canary, "b": "\x00"}):
            with pytest.raises(Refused) as refused:
                await ask(conn, {**edit, "settings": settings}, source_id=one_source)
            said.append(refused.value)
        with pytest.raises(Refused) as refused:
            await ask(conn, {**edit, "settings": {"a": canary}}, source_id=uuid4())
        said.append(refused.value)
        for result in ({"a": canary, "b": [1e308] * 300}, {"a": canary, "b": "\x00"}):
            with pytest.raises(OperatorRequestError) as caught:
                await requests.finish(conn, number, "console", result)
            said.append(caught.value)
        assert await requests.finish(conn, number, "console", {"a": canary})
        said.append(await requests.get(conn, number))
    for each in said:
        assert each is not None
        assert canary not in f"{each!r} {each}"
        assert not isinstance(each, BaseException) or each.__suppress_context__
    assert canary not in caplog.text


async def test_the_insert_support_makes_what_it_says(requests_conn: AConn) -> None:
    """The rows of these tests are in the state that they are asked for."""
    conn = requests_conn
    for state, stored in STORED.items():
        number = await put(conn, state)
        assert (await row(conn, number))["state"] == stored
    assert (await row(conn, await insert(conn, needs_person=False)))["state"] == "queued"
