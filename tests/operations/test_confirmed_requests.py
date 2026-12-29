"""What a client asks for and a person confirms (``docs/work/M13-25.md`` criteria 2, 4 to 8, 10 and
14): an edit, a removal, a retirement and the switches of an operator, through the client's tools,
the console's routes and the part that carries requests out. Real PostgreSQL, synthetic data.

Mutations: the size not measured; the check of the settings left out before asking; the digest not
given to ``remove``; a null digest never compared; the mark taken by the confirmation of a removal
or a retirement; exception 2 left out at each moment; ``enable`` without the list;
the changes worked out from the stored form."""

from __future__ import annotations

import asyncio
import json
import logging
import unicodedata
from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_requests
from brain.core.operator_token import OPERATOR_NAME
from brain.operations.mcp_change_texts import TOOLS
from brain.operations.request_shown_policy import CONSOLE_NAME, whole
from tests.core.operator_request_support import put
from tests.operations.confirmed_support import (
    DONE,
    HELPER,
    NAMES,
    asked,
    carried,
    collection,
    confirmed,
    identity,
    in_queue,
    refusal,
    retired,
)
from tests.operations.console_write_support import ENTERED, stated
from tests.operations.request_tool_support import Bench, Json, Rig, put_ended, requests
from tests.operations.support import operator
from tests.operations.test_console_unreadable import FORMS, spoil
from tests.operations.unconfirmed_support import marked

pytestmark = pytest.mark.anyio

OLD = {"base_url": "https://a.example.org"}
NEW = {"base_url": "https://b.example.org"}
REMOVE = {"action": "remove"}


async def confirmed_source(bench: Bench, name: str = "wiki", config: Any = OLD) -> Json:
    """Settings that a person has confirmed: a source of the console."""
    return await bench.add(name, config)


async def edit_asked(rig: Rig, source: Json, config: Any, **keys: Any) -> int:
    told = await rig.both.edit(source, config, **keys)
    assert not told.error, told.text
    found = json.loads(told.text)["request"]
    assert (found["state"], found["needs_person"]) == ("waiting", True)
    return int(found["number"])


# --- criterion 2 ----------------------------------------------------------------------------------


async def test_an_edit_is_stored_by_the_confirmation_alone(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", ENTERED)
        number = await edit_asked(rig, source, {**ENTERED, "n": 1})
        assert await rig.rows() == 1
        assert await bench.detail(source) == source
        seen = await confirmed(rig, number)
        assert seen["proposed"]["settings"] == {**ENTERED, "n": 1}
        assert await rig.outcome(number) == DONE
        now = await bench.detail(source)
        assert now["settings"] == {**ENTERED, "n": 1}
        assert now["settings_digest"] != source["settings_digest"]
        assert source["credential_state"] == "ready"
        assert now["credential_state"] == "outdated"


async def test_an_edit_of_settings_that_have_changed_asks_nothing(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        await bench.edited(source, NEW)
        told = await rig.both.edit(source, {**OLD, "page": "2"})
        assert told.error
        assert json.loads(told.text)["error"]["code"] == "changed"
        assert await rig.rows() == 0


async def test_a_second_edit_waits_behind_the_first(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        first = await edit_asked(rig, source, NEW)
        told = await rig.both.edit(source, {**OLD, "page": "2"})
        error = json.loads(told.text)["error"]
        assert (error["code"], error["number"]) == ("already_waiting", first)
        assert await rig.rows() == 1


async def test_of_two_confirmed_edits_the_second_finds_other_settings(bench: Bench) -> None:
    async with requests(bench, performs=False) as rig:
        source = await confirmed_source(bench)
        first = await edit_asked(rig, source, NEW)
        await confirmed(rig, first)
        second = await edit_asked(rig, source, {**OLD, "page": "2"})
        await confirmed(rig, second)
    async with requests(bench) as rig:
        assert await rig.outcome(first) == DONE
        assert await rig.outcome(second) == ("failed", "changed", [("failed", "changed")])
        assert (await bench.detail(source))["settings"] == NEW


@pytest.mark.parametrize(("size", "asks"), [(65_536, True), (65_537, False)])
async def test_the_size_of_the_settings(bench: Bench, size: int, asks: bool) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        # What the bound counts is the settings as they are stored.
        ((empty,),) = await bench.rows("SELECT octet_length(%s::jsonb::text)", '{"text": ""}')
        told = await rig.both.edit(source, {"text": "x" * (size - empty)})
        assert told.error is not asks, told.text
        assert await rig.rows() == int(asks)


async def test_edit_is_not_asked_for_at_the_route_of_the_requests(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        step = {"action": "edit", "settings": NEW, "schedule": None, "reconcile_schedule": None}
        body = {"source": source["id"], "expected_digest": source["settings_digest"]}
        status, error = await rig.asked(json.dumps({**body, "steps": [step]}).encode())
        assert (status, error["code"]) == (422, "invalid")
        assert await rig.rows() == 0


# --- criterion 4: what cannot be shown whole ------------------------------------------------------


@pytest.mark.parametrize(("count", "whole"), [(200, True), (201, False)])
async def test_an_edit_with_more_changes_than_are_listed(
    bench: Bench, count: int, whole: bool
) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        wanted = {**OLD, **{f"k{n:04}": n for n in range(count)}}
        number = await edit_asked(rig, source, wanted)
        seen = await rig.read(number)
        assert (seen["confirmable"], seen["why_not"]) == (whole, None if whole else "invalid")
        if not whole:
            status, error = await rig.confirm(seen)
            assert (status, error["code"]) == (422, "invalid")
            assert (await rig.get(number))["state"] == "waiting"
            assert await bench.detail(source) == source
            assert (await rig.reject(number))[0] == 200


@pytest.mark.parametrize(
    "settings", [{"text": "x" * 70_000}, {"token_ref": 7}], ids=["too large", "not workable"]
)
async def test_a_proposal_that_no_client_can_have_asked_for(bench: Bench, settings: Json) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        step = {
            "action": "edit",
            "settings": settings,
            "schedule": None,
            "reconcile_schedule": None,
        }
        number = await put(
            bench.conn,
            "waiting",
            steps=[step],
            source_id=UUID(source["id"]),
            settings_digest=source["settings_digest"],
        )
        seen = await rig.read(number)
        if seen["proposed"] is None or settings.get("text"):
            assert (seen["confirmable"], seen["why_not"]) == (False, "invalid")
            status, error = await rig.confirm(seen)
            assert (status, error["code"]) == (422, "invalid")
            assert await bench.detail(source) == source


async def test_the_changes_are_those_of_what_is_shown(bench: Bench) -> None:
    """A row that was written another way holds a value under a refused key."""
    async with requests(bench) as rig:
        source = await bench.ready("wiki", ENTERED)
        await bench.conn.execute(
            "UPDATE sources SET config = config || %s::jsonb WHERE id = %s",
            ('{"password": "canary-hidden"}', source["id"]),
        )
        source = await bench.detail(source)
        number = await edit_asked(rig, source, {"token_ref": "console:other"})
        seen = await rig.read(number)
        told = await rig.tool("get_request", number=number)
        assert not told.error, told.text
        for proposed in (seen["proposed"], json.loads(told.text)["request"]["proposed"]):
            found = {each["where"]: each for each in proposed["changes"]}
            assert found["settings.token_ref"]["before"] == "console:token"
            assert found["settings.token_ref"]["after"] == "console:other"
            assert found["settings.password"]["before"] is None
            assert "canary-hidden" not in json.dumps(proposed)
            assert "ui." not in json.dumps(proposed["changes"])


# --- criteria 5 and 6 -----------------------------------------------------------------------------


async def test_a_removal_of_a_draft_that_fails_leaves_the_mark(bench: Bench) -> None:
    async with requests(bench, performs=False) as rig:
        source = await rig.both.add("draft", OLD)
        number = await asked(rig, "remove_source", source)
        await confirmed(rig, number)
        assert not (await rig.both.edit(source, NEW)).error  # the client still changes it
    async with requests(bench) as rig:
        assert (await rig.outcome(number))[:2] == ("failed", "changed")
        assert await marked(bench.conn, UUID(source["id"]))


async def test_files_that_cannot_be_deleted(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", ENTERED)

        def stuck(*_: Any, **__: Any) -> None:
            raise OSError("synthetic")

        number = await asked(rig, "remove_source", source)
        monkeypatch.setattr("os.unlink", stuck)
        monkeypatch.setattr("os.remove", stuck)
        await confirmed(rig, number)
        state, code, _ = await rig.outcome(number)
        report = (await rig.get(number))["result"]["steps"][0]["report"]
        monkeypatch.undo()
        removed = (await bench.detail(source))["state"] == "removed"
        assert removed, (state, code, report)
        assert bench.files() != [], (state, code, report)
        assert (state, code, report) == ("done", None, {"credentials_left": True})


async def test_a_retirement_leaves_the_mark(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await rig.both.add("draft", OLD)
        await collection(bench, source)
        number = await asked(rig, "retire_collection", source, collection="A")
        await carried(rig, number)
        assert await retired(bench, source)
        assert await marked(bench.conn, UUID(source["id"]))


async def test_the_removal_of_a_source(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", ENTERED)
        number = await asked(rig, "remove_source", source)
        assert await bench.detail(source) == source
        await carried(rig, number)
        assert bench.files() == []
        listed = {each["name"] for each in (await bench.ok("GET", ""))["sources"]}
        assert "wiki" not in listed or (await bench.detail(source))["state"] == "removed"
        again = await rig.both.call("add_source", **bench.definition("wiki", OLD))
        assert again.error, again.text


@pytest.mark.parametrize("when", ["confirmation", "step"])
async def test_a_removal_without_a_digest_whose_settings_become_readable(
    bench: Bench, when: str
) -> None:
    async with requests(bench, performs=False) as rig:
        source = await confirmed_source(bench)
        ((config,),) = await bench.rows(
            "SELECT config::text FROM sources WHERE id = %s", UUID(source["id"])
        )
        await spoil(bench, source, FORMS["integer"])
        number = int(
            (await rig.ok("remove_source", source=source["id"], expected_digest=None))["request"][
                "number"
            ]
        )
        seen = await rig.read(number)
        assert (seen["settings_digest"], seen["confirmable"]) == (None, True)
        if when == "step":
            assert (await rig.confirm(seen))[0] == 202
        await bench.conn.execute(
            "UPDATE sources SET config = %s WHERE id = %s", (config, source["id"])
        )
        if when == "confirmation":
            status, error = await rig.confirm(seen)
            assert (status, error["code"]) == (409, "changed")
    if when == "step":
        async with requests(bench) as rig:
            assert await rig.outcome(number) == ("failed", "changed", [("failed", "changed")])
    assert (await bench.detail(source))["state"] != "removed"


async def test_a_source_that_somebody_else_has_removed(bench: Bench) -> None:
    async with requests(bench, performs=False) as rig:
        source = await confirmed_source(bench)
        number = await asked(rig, "remove_source", source)
        await confirmed(rig, number)
        await bench.ok("DELETE", f"/{source['id']}")
    async with requests(bench) as rig:
        assert (await rig.outcome(number))[:2] == ("failed", "removed")


# --- criterion 7 ----------------------------------------------------------------------------------


async def test_a_collection_is_retired_and_taken_back(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        await collection(bench, source)
        number = await asked(rig, "retire_collection", source, collection="A")
        seen = await rig.read(number)
        shown = seen["proposed"]["collection"]
        assert (shown["external_id"], shown["state"], shown["items"]) == ("A", "live", 0)
        assert seen["proposed"]["window_seconds"] is None
        assert not await retired(bench, source)
        await carried(rig, number)
        assert await retired(bench, source)
        number = await asked(rig, "reinstate_collection", source, collection="A")
        await carried(rig, number)
        assert not await retired(bench, source)


@pytest.mark.parametrize(
    "wrong", ["A ", "a", unicodedata.normalize("NFD", "é")], ids=["blank", "case", "form"]
)
async def test_a_collection_that_is_not_written_like_that(bench: Bench, wrong: str) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        await collection(bench, source, "é" if wrong not in ("A ", "a") else "A")
        arguments = {"source": source["id"], "expected_digest": source["settings_digest"]}
        told = await rig.tool("retire_collection", **arguments, collection=wrong)
        if not told.error:  # asked for: nobody can confirm what is not there
            number = json.loads(told.text)["request"]["number"]
            seen = await rig.read(number)
            assert (seen["proposed"]["collection"], seen["confirmable"]) == (None, False)


async def test_a_source_whose_settings_cannot_be_read_is_left_to_the_command(
    bench: Bench,
) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        await collection(bench, source)
        await spoil(bench, source, FORMS["integer"])
        told = await rig.tool(
            "retire_collection",
            source=source["id"],
            expected_digest=source["settings_digest"],
            collection="A",
        )
        assert told.error, told.text
        (tool,) = [each for each in TOOLS if each.name == "retire_collection"]
        assert "brain.operations.retire" in (tool.description or "")
        assert await rig.rows() == 0


# --- criterion 8 ----------------------------------------------------------------------------------


async def switch(rig: Rig, action: str, name: str = HELPER) -> int:
    return await asked(rig, "change_operator", name=name, action=action)


async def test_an_operator_is_added_blocked_and_allowed(bench: Bench) -> None:
    async with requests(bench, operator_identities=NAMES) as rig:
        for action, then in (("add", True), ("disable", False), ("enable", True)):
            number = await switch(rig, action)
            assert await identity(bench) is (None if action == "add" else not then)
            found = await carried(rig, number)
            assert found["result"]["steps"][0]["report"]["changed"] is True
            assert await identity(bench) is then


@pytest.mark.parametrize(
    ("action", "name", "code"),
    [
        ("add", "unlisted", "not_listed"),
        ("enable", "helper", "unknown"),
        ("disable", "helper", "unknown"),
    ],
)
async def test_what_is_refused_of_an_operator(
    bench: Bench, action: str, name: str, code: str
) -> None:
    async with requests(bench, operator_identities=NAMES) as rig:
        number = await switch(rig, action, name)
        await confirmed(rig, number)
        await rig.ended(number)
        assert refusal(await rig.get(number)) == ("failed", "invalid", code)


@pytest.mark.parametrize(
    ("action", "name", "code"),
    [("enable", "unlisted", "not_listed"), ("add", HELPER, "disabled")],
)
async def test_a_disabled_identity_stays_off(
    bench: Bench, action: str, name: str, code: str
) -> None:
    await operator(bench.conn, name, enabled=False)
    async with requests(bench, operator_identities=NAMES) as rig:
        number = await switch(rig, action, name)
        await confirmed(rig, number)
        await rig.ended(number)
        assert refusal(await rig.get(number)) == ("failed", "invalid", code)
    assert await identity(bench, name) is False


async def test_the_operator_of_the_command_is_not_blocked_here(bench: Bench) -> None:
    """At each of the three moments: when it is asked for, when it is confirmed, at the step."""
    await operator(bench.conn, HELPER)
    await operator(bench.conn, "operator")
    step = {"action": "operator_disable", "name": "operator"}
    async with requests(bench, performs=False) as rig:
        told = await rig.both.call("change_operator", name="operator", action="disable")
        assert told.error, told.text
        assert await rig.rows() == 0
        number = await put(bench.conn, "waiting", steps=[step])
        seen = await rig.read(number)
        status, error = await rig.confirm(seen)
        assert (status, error["code"]) == (422, "invalid"), error
        await rig.reject(number)
        queued = await in_queue(bench, None, step, by=HELPER)
    async with requests(bench, operator_identities=NAMES) as rig:
        assert (await rig.outcome(queued))[:2] == ("failed", "invalid")
    assert await identity(bench, "operator") is True


async def test_the_client_can_block_itself(bench: Bench) -> None:
    async with requests(bench) as rig:
        number = await switch(rig, "disable", "operator-mcp")
        other = await asked(rig, "change_operator", name=HELPER, action="add")
        await confirmed(rig, number)
        async with asyncio.timeout(30):
            while (await rig.stored(number))["state"] in ("queued", "running"):
                await asyncio.sleep(0.005)
        assert (await rig.stored(number))["state"] == "done"
        assert (await rig.through("GET", f"/api/requests/{number}"))[0] == 403
        assert await identity(bench, "operator-mcp") is False
        status, error = await rig.confirm(await rig.read(other))
        assert status == 409, error


async def test_an_identity_that_holds_principals_is_not_enabled(bench: Bench) -> None:
    await operator(bench.conn, HELPER, enabled=False)
    await bench.conn.execute(
        "INSERT INTO service_identity_principals (name, principal) "
        "VALUES (%s, 'fake:user/synthetic')",
        (HELPER,),
    )
    async with requests(bench, operator_identities=NAMES) as rig:
        number = await switch(rig, "enable")
        await confirmed(rig, number)
        await rig.ended(number)
        assert refusal(await rig.get(number)) == ("failed", "invalid", "not_empty")
        assert await identity(bench) is False


# --- criterion 10 ---------------------------------------------------------------------------------


async def test_two_confirmations_without_a_source(bench: Bench) -> None:
    async with requests(bench, performs=False, operator_identities=NAMES) as rig:
        number = await switch(rig, "add")
        seen = await rig.read(number)
        found = [await rig.confirm(seen), await rig.confirm(seen)]
        assert [status for status, _ in found] == [202, 409]


@pytest.mark.parametrize("state", ["rejected", "expired", "withdrawn", "failed"])
async def test_what_is_over_is_refused_before_anything_else(bench: Bench, state: str) -> None:
    async with requests(bench, performs=False) as rig:
        steps = [{"action": "operator_add", "name": HELPER}]
        if state == "failed":
            number = await put_ended(bench.conn, state, steps, "test_failed")
        else:
            number = await put(bench.conn, state, steps=steps)
        await operator(bench.conn, "operator-mcp", enabled=False)  # the asker is off too
        status, error = await rig.confirm(await rig.read(number))
        assert status in (409, 422)
        assert error["code"] != "asker_off"


# --- criterion 14 ---------------------------------------------------------------------------------


async def test_the_values_are_in_no_record(bench: Bench, caplog: pytest.LogCaptureFixture) -> None:
    canaries = ("canary-setting", "canary-collection-id", "canary-collection-name", "canary-name")
    caplog.set_level(logging.DEBUG)
    async with requests(bench, operator_identities=[*NAMES, "canary-name"]) as rig:
        source = await confirmed_source(bench)
        await sources_of(bench, source, "canary-collection-id", "canary-collection-name")
        number = await edit_asked(rig, source, {**OLD, "label": "canary-setting"})
        await carried(rig, number)
        now = await bench.detail(source)
        await carried(
            rig, await asked(rig, "retire_collection", now, collection="canary-collection-id")
        )
        await carried(rig, await switch(rig, "add", "canary-name"))
        written = "\n".join(
            f"{each.getMessage()} {getattr(each, 'fields', '')} {each.args}"
            for each in caplog.records
            if each.name.startswith("brain")
        )
        for canary in (*canaries, now["settings_digest"]):
            assert canary not in written, canary
    assert operator_requests is not None


async def sources_of(bench: Bench, source: Json, external_id: str, name: str) -> None:
    from brain.core.catalog import sources

    await sources.upsert_collection(bench.conn, UUID(source["id"]), external_id, name)


# --- criterion 2: the refusals --------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"settings": {"password": "x"}},
        {"settings": {"a_ref": "database_password"}},
        {"settings": {"url": "https://user:pw@a.invalid/x"}},
        {"settings": {}, "schedule": "bad"},
        {"settings": {}, "reconcile_schedule": "bad"},
    ],
    ids=["secret key", "platform secret", "address", "schedule", "reconcile"],
)
async def test_what_the_consoles_edit_refuses_is_refused_alike(bench: Bench, change: Json) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        keys = {key: value for key, value in change.items() if key != "settings"}
        _, code, field = await bench.refused(
            "PUT", f"/{source['id']}", bench.edit(source, change["settings"], **keys)
        )
        before = await bench.everything()
        told = await rig.both.edit(source, change["settings"], **keys)
        assert told.error, told.text
        error = json.loads(told.text)["error"]
        assert (error["code"], error["field"]) == (code, field)
        assert await bench.everything() == before


@pytest.mark.parametrize(("state", "count"), [("waiting", 20), ("done", 30)])
async def test_the_bounds_of_asking_hold_for_an_edit(bench: Bench, state: str, count: int) -> None:
    async with requests(bench, performs=False) as rig:
        source = await confirmed_source(bench)
        for _ in range(count):
            if state == "waiting":
                await put(bench.conn, "waiting", steps=[{"action": "operator_add", "name": HELPER}])
            else:
                await put_ended(bench.conn, "done", [{"action": "operator_add", "name": HELPER}])
        before = await bench.everything()
        told = await rig.both.edit(source, NEW)
        assert told.error, told.text
        error = json.loads(told.text)["error"]
        assert error["code"] == "too_many_requests"
        # Who waits for a person frees a place by no time of the clock, so none is said (M13-16).
        assert (error["retry_after"] is None) is (state == "waiting")
        assert await bench.everything() == before


@pytest.mark.parametrize("how", ["on", "off", "unapproved"])
async def test_what_an_edit_does_to_a_confirmed_source(bench: Bench, how: str) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", ENTERED, on=how == "on")
        if how == "unapproved":
            await rig.both.one("unapprove_source", source)
            source = await bench.detail(source)
        # The schedules alone, and the same settings with their keys in another order: at once.
        reordered = dict(reversed(list(ENTERED.items())))
        for config, keys in ((reordered, {}), (ENTERED, {"schedule": "0 * * * *"})):
            told = await rig.both.edit(source, config, **keys)
            assert not told.error, told.text
            assert "request" not in json.loads(told.text)
            source = await bench.detail(source)
        assert await rig.rows() == 0
        number = await edit_asked(rig, source, {**ENTERED, "n": 1}, schedule="0 * * * *")
        assert await bench.detail(source) == source
        # What is asked for next is confirmed by itself (criterion 5).
        await carried(rig, number)
        now = await bench.detail(source)
        assert now["credential_state"] != "ready"
        step = {"action": "approve", "references": [each["name"] for each in now["references"]]}
        asked_for = await rig.both.ok(
            "set_up_source",
            source=now["id"],
            expected_digest=now["settings_digest"],
            steps=[step],
        )
        found = await rig.get(asked_for["request"]["number"])
        assert (found["state"], found["needs_person"]) == ("waiting", True)


def test_the_operator_of_the_command_has_the_name_of_the_consoles_token() -> None:
    assert CONSOLE_NAME == OPERATOR_NAME


def test_who_reads_cannot_confirm_the_disabling_of_their_own_name() -> None:
    step = [{"action": "operator_disable", "name": HELPER}]
    shown = {"name": HELPER}
    assert [whole(step, shown, reader) for reader in (HELPER, "another")] == [False, True]


async def test_a_null_digest_is_not_one_for_a_removed_source(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await confirmed_source(bench)
        await rig.both.bench.ok("DELETE", f"/{source['id']}", stated(source))
        told = await rig.both.call("remove_source", source=source["id"], expected_digest=None)
        assert told.error, told.text
        assert json.loads(told.text)["error"]["code"] == "removed"
        assert await rig.rows() == 0
