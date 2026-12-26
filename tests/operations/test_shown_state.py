"""An approval holds only for the state of the source that was shown (``docs/work/M13-40.md``
criteria 1, 3 to 6 and 11), over the console's API on real PostgreSQL. No limit in seconds decides a
test. Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from brain.core import source_secrets
from brain.core.secret_refs import Secret
from brain.operations import onboard_source
from brain.operations.console_actions import Actions, Ask
from brain.operations.console_credentials import ConsoleCredentials
from brain.operations.console_settings_policy import source_state
from tests.core.operator_request_support import ENABLE, STORED
from tests.operations.console_write_support import (
    VALUE,
    Bench,
    seen,
    shown,
    stated,
)
from tests.operations.mcp_write_support import doors
from tests.operations.request_tool_support import requests
from tests.operations.shown_state_support import FOR_B, A, B, Json, away_and_back, held
from tests.operations.test_console_unreadable import FORMS, spoil
from tests.operations.test_console_write_leaks import Records, capture
from tests.operations.test_request_answers import a_row, waiting
from tests.operations.unconfirmed_support import Held, second_session, until_a_lock

__all__ = ["capture"]
pytestmark = pytest.mark.anyio
CHANGED = (409, "changed", None)
INVALID = (422, "invalid", None)
CRON = "0 1 * * *"

# --- the four requests that compare it ------------------------------------------------------------

Request = Callable[[Json], tuple[str, str, Json]]


def approving(source: Json) -> tuple[str, str, Json]:
    names = [each["name"] for each in source["references"]]
    return "POST", f"/{source['id']}/approve", {**stated(source), "references": names}


def storing(source: Json, value: str = VALUE) -> tuple[str, str, Json]:
    return "PUT", f"/{source['id']}/credentials/token", {**stated(source), "value": value}


def enabling(source: Json) -> tuple[str, str, Json]:
    return "POST", f"/{source['id']}/enable", stated(source)


def editing(source: Json) -> tuple[str, str, Json]:
    """Another schedule in an old form: the settings are still those of A."""
    body = {
        **stated(source),
        "schedule": CRON,
        "reconcile_schedule": source["reconcile_schedule"],
        "settings": source["settings"],
    }
    return "PUT", f"/{source['id']}", body


FOUR: dict[str, Request] = {
    "edit": editing,
    "credential": storing,
    "approve": approving,
    "enable": enabling,
}
EACH = pytest.mark.parametrize("name", FOUR)


async def opened(bench: Bench, *, approved: bool = True, on: bool = False) -> Json:
    """A with a stored credential, as the first person reads it."""
    source = await bench.approve(await bench.store(await bench.add("wiki", A)))
    if on:
        source = (await bench.post(source, "enable"))["source"]
    if not approved:
        source = await bench.post(source, "unapprove")
        source = source["source"]
    assert (source["state"] == "on", source["credential_state"] == "ready") == (on, approved)
    return source


# --- criterion 1: an old view ---------------------------------------------------------------------


@EACH
@pytest.mark.parametrize("approved", [True, False], ids=["approved before", "not approved"])
@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
async def test_nothing_is_done_on_an_old_view(
    bench: Bench, name: str, approved: bool, on: bool
) -> None:
    source = await opened(bench, approved=approved, on=on)
    now = await away_and_back(bench, source)
    assert (now["settings_digest"], now["settings"]) == (source["settings_digest"], A)
    assert now["source_state"] != source["source_state"]
    files = held(bench)
    assert list(files.values()) == [FOR_B]
    # `refused` compares every row of every table.
    assert await bench.refused(*FOUR[name](source)) == CHANGED
    assert held(bench) == files
    assert await bench.job_reads(source) is None
    # The control: on the view of now nothing is `changed`.
    response = await bench.send(*FOUR[name](now))
    if name == "enable" and not on:
        assert response.json()["error"]["code"] == "not_ready"
    else:
        assert response.status_code == 200


async def test_one_of_two_credentials_entered_again_does_not_approve_the_other(
    bench: Bench,
) -> None:
    two = {"token_ref": "console:token", "other_ref": "console:other", "url": A["url"]}
    source = await bench.add("wiki", two)
    for field in ("token", "other"):
        source = await bench.store(source, field=field)
    await away_and_back(bench, source)
    files = held(bench)
    assert await bench.refused(*storing(source)) == CHANGED
    assert await bench.refused(*approving(source)) == CHANGED
    assert held(bench) == files
    assert set(files.values()) == {FOR_B}
    assert await bench.job_reads(source, "other_ref") is None


async def test_a_test_on_an_old_view_stays_as_it_is(bench: Bench) -> None:
    source = await opened(bench)
    await away_and_back(bench, source)
    assert (await bench.post(source, "test"))["report"]["passed"] is True
    assert bench.connector.read == []


async def test_each_answer_of_the_first_view_is_followed(bench: Bench) -> None:
    """The form that is switched on after the scene gets no new state for its next approval."""
    source = await opened(bench)
    now = await bench.post(source, "enable")  # somebody else
    await away_and_back(bench, now["source"])
    for request in (enabling, approving, storing, editing, enabling):
        assert await bench.refused(*request(source)) == CHANGED
    assert await bench.job_reads(source) is None


# --- criterion 3: the value -----------------------------------------------------------------------


async def value(bench: Bench, source: Json) -> str:
    """The state, the same in the detail, in the list and in a waiting request about the source."""
    found = (await bench.detail(source))["source_state"]
    (listed,) = [
        each for each in (await bench.ok("GET", ""))["sources"] if each["id"] == source["id"]
    ]
    assert listed["source_state"] == found
    return str(found)


async def nothing(_: Bench, source: Json) -> Json:
    return source


async def store_again(bench: Bench, source: Json) -> Json:
    return await bench.store(source, "synthetic-second")


async def a_blank(bench: Bench, source: Json) -> Json:
    assert (await bench.send(*storing(source, " "))).status_code == 422
    return source


async def a_temporary_file(bench: Bench, source: Json) -> Json:
    source_secrets.store(bench.settings, UUID(source["id"]), "token", Secret(VALUE), False)
    assert len(bench.files()) == 2
    return source


async def taken_away(bench: Bench, source: Json) -> Json:
    assert source_secrets.delete_all(bench.settings, UUID(source["id"])) == 1
    return await bench.detail(source)


async def try_it(bench: Bench, source: Json) -> Json:
    await bench.post(source, "test")
    return source


async def post(bench: Bench, source: Json, action: str) -> Json:
    found: Json = (await bench.post(source, action))["source"]
    return found


async def stop_what_is_off(bench: Bench, source: Json) -> Json:
    return await post(bench, source, "disable")


async def back(bench: Bench, source: Json) -> Json:
    return await bench.edited(await bench.edited(source, B), A)


async def withdrawn(bench: Bench, source: Json) -> Json:
    return await post(bench, source, "unapprove")


STEPS: dict[str, tuple[bool, bool, Callable[[Bench, Json], Awaitable[Json]]]] = {
    # name: (approved before, the value is the same, what happens)
    "nothing": (True, True, nothing),
    "a second value for the same settings": (True, False, store_again),
    "a value without an approval": (False, False, store_again),
    "the same value once more": (True, False, lambda bench, source: bench.store(source)),
    "a value that is refused": (True, True, a_blank),
    "a store that began": (True, True, a_temporary_file),
    "a file taken away by hand": (True, False, taken_away),
    "a test": (True, True, try_it),
    "switching off what is off": (True, True, stop_what_is_off),
    "other settings": (True, False, lambda bench, source: bench.edited(source, B)),
    "another schedule": (
        True,
        False,
        lambda bench, source: bench.edited(source, A, schedule=CRON),
    ),
    "A, B, A": (False, False, back),
    "A, B, A, approved before": (True, False, back),
    "an approval": (False, False, lambda bench, source: bench.approve(source)),
    "another approval": (True, False, lambda bench, source: bench.approve(source)),
    "switching on": (True, False, lambda bench, source: post(bench, source, "enable")),
    "an approval taken away": (True, False, withdrawn),
}


@pytest.mark.parametrize("step", STEPS)
async def test_when_the_value_is_another_one(bench: Bench, step: str) -> None:
    approved, same, happens = STEPS[step]
    source = await opened(bench, approved=approved)
    before = await value(bench, source)
    assert before == source["source_state"]
    after = await happens(bench, source)
    assert after["source_state"] == await value(bench, source)  # the answer of the write
    assert (after["source_state"] == before) is same


async def test_a_refused_store_that_takes_an_old_approval_away_does_not_change_it(
    bench: Bench,
) -> None:
    source = await bench.edited(await opened(bench), B)
    assert source["credential_state"] == "outdated"
    await a_blank(bench, source)
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []
    assert await value(bench, source) == source["source_state"]


@pytest.mark.parametrize(
    ("table", "column"),
    [("sources", "updated_at"), ("source_secret_bindings", "bound_at")],
)
async def test_the_last_digit_of_each_time_counts(bench: Bench, table: str, column: str) -> None:
    source = await opened(bench)
    key = "id" if table == "sources" else "source_id"
    found = []
    for moment in ("2026-12-26 09:00:00.123456+00", "2026-12-26 09:00:00.123457+00"):
        await bench.rows(f"UPDATE {table} SET {column} = %s WHERE {key} = %s", moment, source["id"])
        now = await bench.detail(source)
        found.append(now["source_state"])
        assert (await bench.send(*approving(now))).status_code == 200  # the comparison has it too
    assert len(set(found)) == 2


def test_the_value_is_made_of_the_id_the_two_times_and_what_is_stored() -> None:
    source_id, other = UUID(int=1), UUID(int=2)
    at = datetime(2026, 12, 26, 9, 0, 0, 0, UTC)
    later = at + timedelta(microseconds=1)
    second = 1_700_000_000 * 10**9
    files: list[dict[str, int] | None] = [
        None,  # nobody could look
        {},
        {"token": second},
        {"token": second + 1},  # the last nanosecond
        {"other": second},
        {"token": second, "other": second},
        {"token": second, "other": second + 1},
        {"token": second + 1, "other": second},
    ]
    values = [
        source_state(each, updated, approved, stored)
        for each in (source_id, other)
        for updated in (at, later)
        for approved in (None, at, later)
        for stored in files
    ]
    assert len(set(values)) == 12 * len(files)
    assert all(len(each) == 64 and set(each) <= set("0123456789abcdef") for each in values)
    away = timezone(timedelta(hours=5, minutes=30))
    moved = at.astimezone(away)
    assert values[len(files) + 1] == source_state(source_id, moved, moved, {})
    turned = {"other": second + 1, "token": second}
    assert source_state(source_id, at, None, turned) == values[6]  # in whatever order they came


async def test_a_request_that_waits_gives_the_state_of_its_source(bench: Bench) -> None:
    source = await opened(bench)
    number = await waiting(bench, source, [ENABLE])
    async with requests(bench, performs=False) as rig:
        found = await rig.get(number)
        assert found["source_state"] == source["source_state"]
        assert found["source_detail"]["source_state"] == source["source_state"]
        for state in STORED:
            row = await a_row(bench, state, [ENABLE], source_id=UUID(source["id"]))
            given = (await rig.get(row))["source_state"]
            assert given == (source["source_state"] if state == "waiting" else None), state
        nowhere = await waiting(bench, None, [{"action": "retire", "source_name": "x"}])
        assert (await rig.get(nowhere))["source_state"] is None


@pytest.mark.parametrize("approved", [True, False])
async def test_settings_that_cannot_be_read_have_a_state_in_a_request_alone(
    bench: Bench, approved: bool
) -> None:
    source = await opened(bench, approved=approved)
    number = await waiting(bench, source, [{"action": "remove"}])
    await spoil(bench, source, FORMS["integer"])
    async with requests(bench, performs=False) as rig:

        async def given() -> str:
            found = await rig.get(number)
            assert found["source_detail"] is None
            return str(found["source_state"])

        ((updated, bound),) = await bench.rows(
            "SELECT updated_at, bound_at FROM sources "
            "LEFT JOIN source_secret_bindings ON source_id = id"
        )
        times = source_secrets.held(bench.settings, [UUID(source["id"])])[UUID(source["id"])].times
        assert set(times) == {"token"}
        before = await given()
        assert before == source_state(UUID(source["id"]), updated, bound, times)
        assert (bound is not None) is approved
        await bench.rows("UPDATE sources SET updated_at = now()")
        changed = await given()
        assert changed != before
        await bench.rows("DELETE FROM source_secret_bindings")
        assert (await given() != changed) is approved
    ((listed),) = (await bench.ok("GET", ""))["sources"]
    assert (listed["settings_digest"], listed["source_state"]) == (None, None)


# --- criterion 4: ordinary work -------------------------------------------------------------------


async def test_two_credentials_and_an_approval_in_one_go(bench: Bench) -> None:
    source = await bench.add("wiki", {**A, "other_ref": "console:other"})
    for field in ("token", "other"):
        source = await bench.store(source, field=field)
    source = await bench.approve(source)
    assert source["credential_state"] == "ready"
    source = await bench.approve(source)  # twice, from the last answer
    source = await post(bench, source, "enable")
    for _ in range(2):  # off and on again on the same card
        source = await post(bench, await post(bench, source, "disable"), "enable")
    source = await bench.edited(source, {**B, "other_ref": "console:other"})
    for field in ("token", "other"):  # the first one takes the old approval away
        source = await bench.store(source, FOR_B, field)
    source = await bench.approve(source)
    assert (source["state"], source["credential_state"]) == ("on", "ready")
    assert await bench.job_reads(source) == FOR_B


@pytest.mark.parametrize("how", ["refused", "fails"])
async def test_a_store_that_ended_badly_is_sent_again_as_it_was(
    bench: Bench, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It took the approval for the old settings away, in a commit of its own."""
    source = await bench.edited(await opened(bench), B)
    if how == "refused":
        response = await bench.send(*storing(source, " "))
        assert response.status_code == 422
    else:
        with monkeypatch.context() as patched:

            def fails(*_: Any) -> None:
                raise source_secrets.SourceSecretsUnavailable("synthetic")

            patched.setattr(source_secrets, "store", fails)
            assert (await bench.send(*storing(source))).status_code == 409
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []
    source = await bench.store(source, FOR_B)
    assert (await bench.send(*approving(source))).status_code == 200
    assert await bench.job_reads(source) == FOR_B


async def test_an_approval_whose_answer_was_lost_is_changed_when_it_is_sent_again(
    bench: Bench,
) -> None:
    source = await opened(bench, approved=False)
    await bench.approve(source)
    assert await bench.refused(*approving(source)) == CHANGED
    found = await bench.detail(source)
    assert found["credential_state"] == "ready"
    assert await bench.job_reads(source) == VALUE


# --- criterion 5: under the lock ------------------------------------------------------------------


@EACH
@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
async def test_the_scene_commits_while_the_request_waits_for_the_row(
    bench: Bench, name: str, on: bool
) -> None:
    """Mutation: compared before the lock is taken, the state is still the one that was shown."""
    source = await opened(bench, on=on)
    files = held(bench)
    async with second_session(bench.url) as other:
        async with other.transaction():
            await onboard_source.locked(other, UUID(source["id"]))
            waits = asyncio.create_task(bench.send(*FOUR[name](source)))
            await until_a_lock(bench.conn)
            # What A, B, A leaves: the same settings, a later change, and no approval.
            await other.execute("UPDATE sources SET updated_at = now()")
            await other.execute("DELETE FROM source_secret_bindings")
        response = await waits
    assert (response.status_code, response.json()["error"]["code"]) == (409, "changed")
    assert held(bench) == files
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []
    assert await bench.job_reads(source) is None


async def test_the_scene_between_the_two_transactions_of_a_store(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store takes an approval for other settings away first, and locks the row anew to write.
    Mutation: the state compared in the first of the two alone."""
    two = {**A, "other_ref": "console:other"}
    source = await bench.add("wiki", two)
    for field in ("token", "other"):
        source = await bench.store(source, field=field)
    real = ConsoleCredentials._drop_other_approval

    async def and_the_scene(self: ConsoleCredentials, ask: Ask) -> None:
        monkeypatch.setattr(ConsoleCredentials, "_drop_other_approval", real)
        await real(self, ask)
        await away_and_back(bench, source)

    monkeypatch.setattr(ConsoleCredentials, "_drop_other_approval", and_the_scene)
    response = await bench.send(*storing(source))
    assert (response.status_code, response.json()["error"]["code"]) == (409, "changed")
    assert set(held(bench).values()) == {FOR_B}


async def test_a_change_after_the_approval_voids_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await opened(bench, approved=False)
    approves = Held(monkeypatch, Actions, "done")
    approval = asyncio.create_task(bench.send(*approving(source)))
    await approves.wait(approval)

    async def change() -> None:
        async with second_session(bench.url) as other, other.transaction():
            await onboard_source.locked(other, UUID(source["id"]))
            await other.execute(
                "UPDATE sources SET updated_at = now(), "
                "config = jsonb_set(config, '{url}', to_jsonb(%s::text))",
                (B["url"],),
            )

    changing = asyncio.create_task(change())
    await until_a_lock(bench.conn)
    approves.release()
    assert (await approval).json()["source"]["credential_state"] == "ready"
    await changing
    assert (await bench.detail(source))["credential_state"] == "outdated"
    assert await bench.job_reads(source) is None


# --- criterion 6: the bodies ----------------------------------------------------------------------


@EACH
async def test_a_person_has_to_say_exactly_what_was_shown(bench: Bench, name: str) -> None:
    source, other = await opened(bench), await bench.add("other", A)
    method, path, good = FOUR[name](source)
    state = good["shown_state"]
    last = "1" if state[-1] == "0" else "0"
    assert await bench.refused(method, path, {**good, "shown_state": state[:-1] + last}) == CHANGED
    for wrong in ("", state.upper(), state + " ", other["source_state"], good["expected_digest"]):
        assert await bench.refused(method, path, {**good, "shown_state": wrong}) == CHANGED
    del good["shown_state"]
    assert await bench.refused(method, path, good) == CHANGED  # a page older than its server
    for value in (None, 7, True, [state], {"state": state}):
        assert await bench.refused(method, path, {**good, "shown_state": value}) == INVALID
    assert (await bench.send(method, path, {**good, "shown_state": state})).status_code == 200


async def test_a_test_does_not_have_the_key(bench: Bench) -> None:
    source = await opened(bench)
    path = f"/{source['id']}/test"
    assert await bench.refused("POST", path, stated(source)) == INVALID
    assert (await bench.send("POST", path, seen(source))).status_code == 200


async def test_a_clients_edit_that_changes_nothing_writes_nothing(
    bench: Bench, capture: Records
) -> None:
    """Else a client that repeats itself would make each form and each click `changed`."""
    source = await opened(bench)
    times = "SELECT updated_at FROM sources WHERE id = %s"
    before = await bench.rows(times, source["id"])
    async with doors(bench) as both:
        capture.told()
        for _ in range(3):
            assert not (await both.edit(source, source["settings"])).error
        told = [fields for message, fields in capture.told() if message == "console write"]
        assert [(each["action"], each["changed"]) for each in told] == [("edit", False)] * 3
        assert await bench.rows(times, source["id"]) == before
        # A form, a click, and what a person would confirm beside it.
        assert await value(bench, source) == source["source_state"]
        source = await bench.approve(source)
        source = await post(bench, source, "enable")
        # The control: another schedule is a change, and needs no state.
        assert not (await both.edit(source, source["settings"], schedule=CRON)).error
        assert await bench.rows(times, source["id"]) != before
        assert await bench.refused(*approving(source)) == CHANGED


async def test_a_clients_draft_is_edited_without_the_key(bench: Bench) -> None:
    async with doors(bench) as both:
        draft = await both.add("draft", {"url": A["url"]})
        assert not (await both.edit(draft, {"url": B["url"]})).error
        now = await bench.detail(draft)
        assert now["settings"] == {"url": B["url"]}
        assert await bench.refused("POST", f"/{draft['id']}/enable", shown(draft)) == CHANGED
        found = await bench.ok("POST", f"/{draft['id']}/enable", shown(now))
        assert found["source"]["state"] == "on"


# --- criterion 11: the records --------------------------------------------------------------------


async def test_the_state_and_the_digest_are_in_no_record(bench: Bench, capture: Records) -> None:
    source = await opened(bench)
    values = [source["source_state"], source["settings_digest"]]
    now = await away_and_back(bench, source)
    for name in FOUR:
        await bench.send(*FOUR[name](source))
    values += [now["source_state"], (await bench.approve(now))["source_state"]]
    texts = " ".join(capture.texts)
    assert "console write refused" in texts  # the control
    assert [each for each in values if each in texts] == []
