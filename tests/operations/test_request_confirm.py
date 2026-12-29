"""A person confirms or rejects what a client asked for (``docs/work/M13-18.md`` criteria 1 and 3 to
7): what is compared, under which lock, in which order, and that the mark of a source goes with a
confirmation of the settings on the screen alone. Real PostgreSQL, both doors. Synthetic data."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.catalog import source_confirmation, sources
from brain.operations.operator_access import MCP_NAME
from brain.operations.operator_read import OperatorReads
from tests.core.operator_request_support import (
    CLOCK,
    CLOCK_PATH,
    ENABLE,
    OTHER_DIGEST,
    STORED,
    TEST,
    put,
)
from tests.operations.console_write_support import ENTERED
from tests.operations.request_tool_support import Bench, Json, Rig, requests
from tests.operations.support import OPERATOR, operator
from tests.operations.test_request_answers import a_row
from tests.operations.test_request_performer import CHANGES
from tests.operations.unconfirmed_support import Held, at_the_load, marked, until_a_lock

pytestmark = pytest.mark.anyio

A = {"base_url": "https://a.example.org"}
B = {"base_url": "https://b.example.org"}
CHANGED = (409, "changed")
DONE = ("done", None, [("done", None)])


async def draft(rig: Rig, name: str = "draft", config: Json = A) -> Json:
    """A source that the client added, which no person has confirmed."""
    return await rig.both.add(name, config)


async def asks(rig: Rig, source: Json) -> int:
    """The client asks for a test that a person has to confirm."""
    found = (await rig.ok("test_source", **rig.about(source)))["request"]
    assert (found["state"], found["needs_person"]) == ("waiting", True)
    return int(found["number"])


async def by_hand(bench: Bench, source: Json | None, *steps: Json, **columns: Any) -> int:
    """A request that waits, also for a source that a person has confirmed."""
    about: Json = {"source_id": None, "settings_digest": None}
    if source is not None:
        about = {"source_id": UUID(source["id"]), "settings_digest": source["settings_digest"]}
    return await put(bench.conn, "waiting", steps=list(steps or [TEST]), **{**about, **columns})


async def says(rig: Rig, seen: Json, **changes: Any) -> tuple[int, str]:
    """The status of a confirmation, and its code or the state that came of it."""
    status, found = await rig.confirm(seen, **changes)
    return status, found.get("code") or found["state"]


async def refused(rig: Rig, seen: Json, **changes: Any) -> tuple[int, str]:
    """The refusal of a confirmation that changed no row of any table."""
    before = await rig.bench.everything()
    found = await says(rig, seen, **changes)
    assert await rig.bench.everything() == before, found
    return found


def used(bench: Bench) -> list[Any]:
    return [each.config for each in bench.connector.sources]


# --- criterion 1 ----------------------------------------------------------------------------------


async def test_a_person_confirms_what_a_client_asked_for(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        await rig.idle()
        assert used(bench) == []
        seen = await rig.read(number)
        assert seen["source_detail"]["settings"] == A
        assert (seen["confirmable"], seen["source_detail"]["unconfirmed"]) == (True, True)
        assert await says(rig, seen) == (202, "queued")
        assert await rig.outcome(number) == DONE
        found = await rig.get(number)
        assert (found["decided_by"], found["asked_by"]) == (OPERATOR, MCP_NAME)
        assert found["result"]["steps"][0]["report"]["passed"] is True
        assert used(bench) == [A]
        assert not await marked(bench.conn, UUID(source["id"]))


async def test_what_a_person_rejects_is_never_carried_out(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        status, found = await rig.reject(number)
        assert (status, found["state"], found["decided_by"]) == (200, "rejected", OPERATOR)
        for _ in range(3):
            assert await refused(rig, seen) == (409, "already_decided")
            rig.performer.wake()
            await rig.idle()
            rig.time.go_on(30)
            await rig.idle()
        assert (await rig.get(number))["state"] == "rejected"
        assert (await rig.stored(number))["started_at"] is None
    async with requests(bench) as rig:  # and by no process that starts later
        await rig.idle()
        assert (await rig.get(number))["result"] is None
    assert used(bench) == []
    assert await marked(bench.conn, UUID(source["id"]))


# --- criterion 3: the settings that were shown ----------------------------------------------------


async def test_an_edit_after_the_reading_and_before_the_click(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        assert not (await rig.both.edit(source, B)).error
        assert await refused(rig, seen) == CHANGED
        # Nor from a new view, while the source is not what was asked about.
        now = await rig.read(number)
        assert (now["confirmable"], now["why_not"]) == (False, "changed")
        assert await refused(rig, now) == CHANGED
        assert (await rig.get(number))["state"] == "waiting"
        assert (await bench.detail(source))["settings"] == B
        assert await marked(bench.conn, UUID(source["id"]))
        assert used(bench) == []


async def test_an_edit_that_waits_for_the_click_is_too_late(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        held = Held(monkeypatch)
        click = asyncio.create_task(says(rig, seen))
        await held.wait(click)
        edit = asyncio.create_task(rig.both.edit(source, B))
        await until_a_lock(bench.conn)
        held.release()
        assert await click == (202, "queued")
        asked = json.loads((await edit).text)["request"]  # asked for, not stored (M13-25)
        assert asked["number"] != number
        assert await rig.outcome(number) == DONE
        assert (await bench.detail(source))["settings"] == A
    assert used(bench) == [A]


async def test_an_edit_that_holds_the_source_when_the_click_comes(bench: Bench) -> None:
    """The state and the settings are those under the lock, not those of before it."""
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        other = await bench.connection()
        async with other:
            async with other.transaction():
                # The settings stay, so that the state alone has changed.
                await other.execute(
                    "UPDATE sources SET updated_at = updated_at + interval '1 second' "
                    "WHERE id = %s",
                    (source["id"],),
                )
                click = asyncio.create_task(says(rig, seen))
                await until_a_lock(bench.conn)
            assert await click == CHANGED
        assert await marked(bench.conn, UUID(source["id"]))


async def test_a_digest_that_is_not_that_of_the_request_and_of_the_source(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=B)
        assert not (await rig.both.edit(source, A)).error
        now = await bench.detail(source)
        other = await draft(rig, "other", {"base_url": "https://other.example.org"})
        number = await asks(rig, now)
        seen = await rig.read(number)
        for each in (source, other):  # an earlier one, and another source's
            assert await refused(rig, seen, shown_digest=each["settings_digest"]) == CHANGED
        for digest in (None, OTHER_DIGEST, seen["settings_digest"].upper()):
            assert await refused(rig, seen, shown_digest=digest) == CHANGED
        # What a page would send that shows the source as it is now, and one that sends what the
        # request says: the third digest is another one.
        assert not (await rig.both.edit(now, B)).error
        changed = await rig.read(number)
        for digest in (changed["settings_digest"], changed["source_detail"]["settings_digest"]):
            assert await refused(rig, changed, shown_digest=digest) == CHANGED
        assert await marked(bench.conn, UUID(source["id"]))
        assert (await rig.get(number))["state"] == "waiting"
        assert not (await rig.both.edit(await bench.detail(source), A)).error  # as it was asked
        assert await says(rig, await rig.read(number)) == (202, "queued")
        assert await rig.outcome(number) == DONE
    assert used(bench) == [A]


async def aged(bench: Bench) -> None:
    """24 hours go by for every session with the clock of :func:`with_a_clock`."""
    await bench.conn.execute("UPDATE moved.ahead SET by = interval '25 hours'")


async def with_a_clock(bench: Bench) -> None:
    """Every new session of this test's database has a clock that :func:`aged` moves."""
    await bench.conn.execute(CLOCK.encode())
    # What a request is shown as is judged by the time of the statement, which is as far ahead.
    await bench.conn.execute(
        "CREATE FUNCTION moved.statement_timestamp() RETURNS timestamptz LANGUAGE sql VOLATILE "
        "RETURN pg_catalog.statement_timestamp() + (SELECT by FROM moved.ahead)"
    )
    ((name,),) = await bench.rows("SELECT current_database()")
    await bench.conn.execute(f'ALTER DATABASE "{name}" SET search_path = {CLOCK_PATH}'.encode())


LOSES = {
    "a rejection": "already_decided",
    "a withdrawal": "already_decided",
    "the expiry": "expired",
}


@pytest.mark.parametrize("place", ["before the looks", "after the looks"])
@pytest.mark.parametrize("name", LOSES)
async def test_a_confirmation_that_loses_leaves_the_mark(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, name: str, place: str
) -> None:
    """The click has the source's lock already. When every look has said yes the core says no, and
    the mark, which that transaction has taken away, is there again."""
    await with_a_clock(bench)
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        module, function = {
            "before the looks": (sources, "lock_state"),
            "after the looks": (source_confirmation, "confirm"),
        }[place]
        held = Held(monkeypatch, module, function)
        click = asyncio.create_task(says(rig, seen))
        await held.wait(click)
        if name == "a rejection":
            assert (await rig.reject(number))[0] == 200
        elif name == "a withdrawal":
            await rig.ok("withdraw_request", number=number)
        else:
            await aged(bench)
        held.release()
        assert await click == (409, LOSES[name])
        assert await marked(bench.conn, UUID(source["id"]))
        await rig.idle()
        rig.time.go_on(30)
        await rig.idle()
        assert (await rig.stored(number))["decided_by"] == (
            OPERATOR if name == "a rejection" else None
        )
    assert used(bench) == []


SECRET_A, SECRET_B = {**A, **ENTERED}, {**B, **ENTERED}


async def away_and_back(bench: Bench, source: Json) -> None:
    """Somebody enters the credential for B, and puts A back."""
    changed = await bench.edited(source, SECRET_B)
    await bench.edited(await bench.store(changed, "canary-for-b"), SECRET_A)


async def switched_off(bench: Bench, source: Json) -> None:
    await bench.post(source, "disable")


async def unapproved(bench: Bench, source: Json) -> None:
    async with requests(bench, performs=False) as rig:
        await rig.both.one("unapprove_source", source)


async def entered_again(bench: Bench, source: Json) -> None:
    await bench.store(source, "canary-entered-again")


SINCE: dict[str, Callable[[Bench, Json], Awaitable[None]]] = {
    "away and back": away_and_back,
    "switched off": switched_off,
    "unapproved": unapproved,
    "entered again": entered_again,
}


@pytest.mark.parametrize(
    ("name", "start"),
    [
        *((name, start) for name in ("away and back",) for start in ("new", "off", "on")),
        *(("switched off", "on"), ("unapproved", "off"), ("unapproved", "on")),
        *(("entered again", start) for start in ("new", "off", "on")),
    ],
)
async def test_an_old_view_with_the_digest_of_now(bench: Bench, name: str, start: str) -> None:
    """``new``: with a credential that nobody has approved."""
    source = await bench.store(await bench.add("wiki", SECRET_A))
    if start != "new":
        source = await bench.approve(source)
    if start == "on":
        source = (await bench.post(source, "enable"))["source"]
    number = await by_hand(bench, source)
    async with requests(bench) as rig:
        seen = await rig.read(number)
        # The controls: nothing happened; and this view stored the credential itself.
        assert seen["source_state"] == source["source_state"]
        await SINCE[name](bench, source)
        now = await rig.read(number)
        assert now["source_detail"]["settings_digest"] == seen["settings_digest"]
        assert now["source_state"] != seen["source_state"]
        assert await refused(rig, seen) == CHANGED
        assert await refused(rig, now, shown_state=seen["source_state"]) == CHANGED
        assert await refused(rig, now, shown_state=None) == CHANGED
        assert (await rig.get(number))["state"] == "waiting"
        assert used(bench) == []
        assert await says(rig, now) == (202, "queued")
        assert (await rig.outcome(number))[0] in ("done", "failed")


async def test_a_view_that_nothing_has_overtaken(bench: Bench) -> None:
    """Nothing happened; and this view has stored the credential itself and read again."""
    source = await bench.ready("wiki", SECRET_A)
    async with requests(bench) as rig:
        number = await by_hand(bench, source)
        assert await says(rig, await rig.read(number)) == (202, "queued")
        assert await rig.outcome(number) == DONE
        number = await by_hand(bench, source)
        await bench.store(await bench.detail(source))
        assert await says(rig, await rig.read(number)) == (202, "queued")
        assert (await rig.outcome(number))[0] == "done"


@pytest.mark.parametrize("confirmed", [True, False])
async def test_a_client_that_changes_nothing_does_not_stop_the_click(
    bench: Bench, confirmed: bool
) -> None:
    """``docs/work/M13-40.md`` criterion 6. Three edits beside the click, with the settings as they
    are."""
    async with requests(bench, performs=False) as rig:
        source = await bench.add("wiki", A) if confirmed else await draft(rig)
        number = await by_hand(bench, source)
        seen = await rig.read(number)
        for _ in range(3):
            assert not (await rig.both.edit(source, A)).error
        assert await says(rig, seen) == (202, "queued")


async def test_a_view_of_another_request_with_the_same_number(bench: Bench) -> None:
    """After a restore of the database the numbers are given out again; the digest does not cover
    the steps."""
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        await bench.conn.execute("ALTER TABLE operator_requests DISABLE TRIGGER ALL")
        await bench.rows("DELETE FROM operator_requests WHERE number = %s", number)
        await bench.conn.execute("ALTER TABLE operator_requests ENABLE TRIGGER ALL")
        ((last,),) = await bench.rows(
            "SELECT setval('operator_requests_number_seq', %s, false)", number
        )
        assert await by_hand(bench, source, TEST, ENABLE) == number == last
        assert await refused(rig, seen) == CHANGED
        await operator(bench.conn, MCP_NAME, enabled=False)
        assert await refused(rig, seen) == CHANGED  # and not that its asker is off
        now = (await rig.page("GET", f"/api/requests/{number}")).json()["request"]
        assert await refused(rig, now) == (409, "asker_off")
        assert await marked(bench.conn, UUID(source["id"]))
    assert used(bench) == []


# --- criterion 4: the test compares again ---------------------------------------------------------


@pytest.mark.parametrize("name", CHANGES)
async def test_a_change_between_the_confirmation_and_the_test(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    change, failed = CHANGES[name]
    async with requests(bench) as rig:
        source = await draft(rig, config={"base_url": "https://old.example.org"})
        number = await asks(rig, source)
        seen = await rig.read(number)

        async def changes() -> None:
            await change(bench, await bench.detail(source))

        at_the_load(monkeypatch, changes)
        assert await says(rig, seen) == (202, "queued")
        assert await rig.outcome(number) == ("failed", failed, [("failed", failed)])
    assert used(bench) == []


# --- criterion 5: 24 hours ------------------------------------------------------------------------


async def test_what_waited_24_hours_cannot_be_confirmed(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        old = await put(
            bench.conn,
            "expired",
            steps=[TEST],
            source_id=UUID(source["id"]),
            settings_digest=source["settings_digest"],
        )
        too_old = await put(
            bench.conn,
            "too old",
            steps=[TEST],
            source_id=UUID(source["id"]),
            settings_digest=source["settings_digest"],
        )
        for number in (old, too_old):
            seen = await rig.read(number)
            assert seen["state"] == "expired"
            assert await refused(rig, seen) == (409, "expired")
            assert (await rig.reject(number))[1]["code"] == "expired"
            assert (await rig.refused("withdraw_request", number=number))["code"] == "expired"
        await rig.idle()
        assert used(bench) == []
        assert (await rig.ok("list_requests"))["waiting"] == 0
        number = await asks(rig, source)  # neither counts for the bound of its source
        assert await says(rig, await rig.read(number)) == (202, "queued")
        assert await rig.outcome(number) == DONE


async def test_24_hours_that_end_while_the_click_waits_for_the_row(bench: Bench) -> None:
    await with_a_clock(bench)
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        other = await bench.connection()
        async with other:
            async with other.transaction():
                await other.execute(
                    "SELECT 1 FROM operator_requests WHERE number = %s FOR UPDATE", (number,)
                )
                click = asyncio.create_task(says(rig, seen))
                await until_a_lock(bench.conn)
                await aged(bench)
            assert await click == (409, "expired")
        assert await marked(bench.conn, UUID(source["id"]))
        assert (await rig.get(number))["state"] == "expired"
    assert used(bench) == []


# --- criterion 6: a second confirmation, and the order of the looks -------------------------------


async def test_two_confirmations_at_once(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)
        held = Held(monkeypatch)
        first = asyncio.create_task(says(rig, seen))
        await held.wait(first)
        second = asyncio.create_task(says(rig, seen))
        await until_a_lock(bench.conn)
        held.release()
        assert await first == (202, "queued")
        assert await second == (409, "already_decided")
        assert await rig.outcome(number) == DONE
        assert await says(rig, seen) == (409, "already_decided")
        await rig.idle()
    assert used(bench) == [A]


@pytest.mark.parametrize("how", ["as it was", "changed", "removed"])
async def test_a_request_that_is_over_says_so_whatever_became_of_its_source(
    bench: Bench, how: str
) -> None:
    source = await bench.add("wiki", A)
    wanted = {each: "already_decided" for each in STORED if each != "waiting"}
    wanted |= {"expired": "expired", "too old": "expired"}
    numbers = {state: await put_about(bench, state, source) for state in wanted}
    async with requests(bench, performs=False) as rig:
        seen = {state: await rig.read(number) for state, number in numbers.items()}
        if how == "changed":
            await bench.edited(source, B)
        elif how == "removed":
            await bench.ok("DELETE", f"/{source['id']}")
        for state, number in numbers.items():
            # Digests and state that nothing has: the state of the request comes first.
            for changes in ({}, {"shown_digest": OTHER_DIGEST, "shown_state": OTHER_DIGEST}):
                assert await refused(rig, seen[state], **changes) == (409, wanted[state]), state
            before = await bench.everything()
            status, error = await rig.reject(number)
            assert (status, error["code"]) == (409, wanted[state])
            assert await bench.everything() == before
            told = await rig.refused("withdraw_request", number=number)
            assert told["code"] == wanted[state]


async def put_about(bench: Bench, state: str, source: Json) -> int:
    digest = source["settings_digest"]
    columns = {"source_id": UUID(source["id"]), "settings_digest": digest}
    return await a_row(bench, state, [ENABLE], needs_person=True, **columns)


# What fails each look, in the order of decision 4, and what it gives.
LOOKS = ("state", "asked_at", "asker", "removed", "digest", "shown_state", "steps")
CODES = {
    **{"state": (409, "already_decided"), "asked_at": CHANGED, "asker": (409, "asker_off")},
    **{"removed": (409, "removed"), "digest": CHANGED, "shown_state": CHANGED},
    "steps": (422, "invalid"),
}
PAIRS = [(first, last) for n, first in enumerate(LOOKS) for last in LOOKS[n:]]


@pytest.mark.parametrize(("first", "last"), PAIRS, ids=[f"{a}-{b}" for a, b in PAIRS])
async def test_the_first_look_that_fails_answers(bench: Bench, first: str, last: str) -> None:
    """Each look alone, and together with each later one."""
    fails = {first, last}
    source = await bench.add("wiki", A)
    steps = [{"action": "paint"}] if "steps" in fails else [TEST]
    async with requests(bench, performs=False) as rig:
        number = await by_hand(bench, source, *steps)
        sent: Json = {}
        if "removed" in fails:
            await bench.ok("DELETE", f"/{source['id']}")
        if "digest" in fails:
            await bench.rows("UPDATE sources SET config = %s WHERE id = %s", *edited_to(B, source))
        seen = await rig.read(number)
        if "digest" in fails:
            sent["shown_digest"] = seen["settings_digest"]
        if "asked_at" in fails:
            sent["asked_at"] = "2026-12-22T14:38:59.000001Z"
        if "shown_state" in fails:
            sent["shown_state"] = OTHER_DIGEST
        if "asker" in fails:
            await operator(bench.conn, MCP_NAME, enabled=False)
        if "state" in fails:
            assert (await rig.reject(number))[0] == 200
        assert await refused(rig, seen, **sent) == CODES[first]


def edited_to(config: Json, source: Json) -> tuple[str, UUID]:
    return json.dumps(config), UUID(source["id"])


# --- criterion 7: the one who asked ---------------------------------------------------------------


@pytest.mark.parametrize("how", ["disabled", "off the list"])
async def test_who_asked_may_not_act_now(bench: Bench, how: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number, other = await asks(rig, source), await by_hand(bench, source)
        seen, listed = await rig.read(number), rig.reads.operators
        assert seen["asker_off"] is False
        if how == "disabled":  # after the reading, before the click
            await operator(bench.conn, MCP_NAME, enabled=False)
        else:
            rig.reads.operators = listed - {MCP_NAME}
        assert await refused(rig, seen) == (409, "asker_off")
        now = await rig.read(number)
        assert (now["asker_off"], now["confirmable"], now["why_not"]) == (True, False, "asker_off")
        assert await marked(bench.conn, UUID(source["id"]))
        assert (await rig.reject(other))[0] == 200  # a rejection carries nothing out
        rig.time.go_on(30)
        await rig.idle()
        assert used(bench) == []
        await operator(bench.conn, MCP_NAME)
        rig.reads.operators = listed
        assert await says(rig, seen) == (202, "queued")
        assert await rig.outcome(number) == DONE


async def test_a_catalog_that_does_not_say_whether_the_asker_may_act(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        seen = await rig.read(number)

        async def is_away(*_: Any) -> bool:
            raise psycopg.OperationalError("the catalog is away")

        before = await bench.everything()
        with monkeypatch.context() as patched:
            patched.setattr(OperatorReads, "may_act", is_away)
            body = {key: seen[key] for key in ("asked_at",)}
            body |= {
                "shown_digest": seen["settings_digest"],
                "shown_state": seen["source_state"],
            }
            path = f"/api/requests/{number}/confirm"
            answer = await rig.page("POST", path, json.dumps(body).encode())
        assert answer.status_code == 503
        assert await bench.everything() == before
        assert await says(rig, seen) == (202, "queued")


async def test_what_a_person_confirmed_goes_on_without_the_client(bench: Bench) -> None:
    """Decision 11: from the click on it is the person's own act."""
    async with requests(bench, performs=False) as rig:
        number = await asks(rig, await draft(rig))
        assert await says(rig, await rig.read(number)) == (202, "queued")
    await operator(bench.conn, MCP_NAME, enabled=False)
    async with requests(bench) as rig:
        async with asyncio.timeout(30):
            while (await rig.stored(number))["state"] in ("queued", "running"):
                await asyncio.sleep(0.005)
        assert (await rig.stored(number))["state"] == "done"
    assert used(bench) == [A]


async def test_a_request_about_no_source_can_be_rejected(bench: Bench) -> None:
    number = await by_hand(bench, None, {"action": "check_index"})
    async with requests(bench, performs=False) as rig:
        seen = await rig.read(number)
        assert (seen["source_state"], seen["source_detail"], seen["why_not"]) == (
            *(None, None),
            "invalid",
        )
        assert await refused(rig, seen) == (422, "invalid")
        assert await refused(rig, seen, shown_state=OTHER_DIGEST) == CHANGED
        assert await refused(rig, seen, shown_digest=OTHER_DIGEST) == CHANGED
        assert (await rig.reject(number))[0] == 200
