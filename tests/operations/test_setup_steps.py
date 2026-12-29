"""A whole source is set up over MCP with one confirmation in the console
(``docs/work/M13-39.md`` criteria 1 to 4, 9, 10, 12 and 14): what is asked for, what a
confirmation looks at, and what is carried out. Real PostgreSQL, a real directory for credentials,
both doors. Synthetic data and canaries only."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any
from uuid import UUID

import pytest

from brain.core.asgi_call import request
from brain.core.connector_api import ConnectorError, Source
from brain.operations import console_actions
from brain.operations.console_credentials import ConsoleCredentials
from brain.operations.database_grants_policy import Role
from brain.operations.operator_access import MCP_NAME
from tests.operations.console_write_support import VALUE, make_bench, shown
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.mcp_support import IDENTITIES
from tests.operations.request_tool_support import Bench, Json, requests, sent_for
from tests.operations.setup_support import (
    ALL,
    APPROVE,
    APPROVE_MOUNTED,
    CREDENTIALS,
    DONE,
    ENABLE,
    MOUNTED,
    PLAIN,
    TEST,
    A,
    B,
    confirm,
    confirmed,
    mount,
    set_up,
    state_of,
    stored,
)
from tests.operations.support import FORBIDDEN_BODY, OPERATOR, AConn
from tests.operations.test_console_write_leaks import Records, capture
from tests.operations.test_leaks import canary
from tests.operations.test_request_confirm import draft, refused, says, used
from tests.operations.test_request_performer import confirmed as confirmed_row
from tests.operations.unconfirmed_support import Held, marked, until_a_lock

pytestmark = pytest.mark.anyio
__all__ = ["capture"]


def with_id(source: Json, name: str) -> str:
    return f"ui.{UUID(source['id']).hex}.{name}"


# --- criterion 1: from an empty platform ----------------------------------------------------------


async def test_a_client_sets_a_source_up_and_a_person_confirms_once(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        await rig.idle()
        assert used(bench) == []
        assert await state_of(bench, source) == (False, False)
        seen = await rig.read(number)
        assert [step["action"] for step in seen["steps"]] == [
            *("credentials", "approve", "test", "enable")
        ]
        await stored(bench, source)
        await confirm(rig, number)
        assert await rig.outcome(number) == ("done", None, [DONE] * 4)
        found = await rig.get(number)
        assert (found["decided_by"], found["asked_by"]) == (OPERATOR, MCP_NAME)
        assert found["result"]["steps"][2]["report"]["passed"] is True
    assert await state_of(bench, source) == (True, True)
    (built,) = bench.connector.sources
    assert built.config["base_url"] == A["base_url"]
    assert bench.connector.read == [VALUE]
    assert not await marked(bench.conn, UUID(source["id"]))


ALONE = {
    "credentials alone": (A, [CREDENTIALS]),
    "approve alone": (A, [APPROVE]),
    "test alone, on a draft": (PLAIN, [TEST]),
    "enable alone": (PLAIN, [ENABLE]),
    "approve, test and enable for a mounted file": (MOUNTED, [APPROVE_MOUNTED, TEST, ENABLE]),
    "test and enable without a credential": (PLAIN, [TEST, ENABLE]),
    "approve and enable": (MOUNTED, [APPROVE_MOUNTED, ENABLE]),
}


@pytest.mark.parametrize("name", ALONE)
async def test_each_step_without_the_others(bench: Bench, name: str) -> None:
    config, steps = ALONE[name]
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=config)
        number = await confirmed(rig, source, *steps)
        assert await rig.outcome(number) == ("done", None, [DONE] * len(steps))
    actions = [step["action"] for step in steps]
    assert await state_of(bench, source) == ("enable" in actions, "approve" in actions)
    assert len(bench.connector.sources) == actions.count("test")


async def test_what_is_done_already_changes_nothing(bench: Bench) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
        first = await confirmed(rig, source, APPROVE_MOUNTED, ENABLE)
        assert (await rig.outcome(first))[0] == "done"
        row = await rig.both.row(source)
        again = await confirmed(rig, await bench.detail(source), ENABLE)
        assert await rig.outcome(again) == ("done", None, [DONE])
        assert await rig.both.row(source) == row


# --- criterion 2: asking --------------------------------------------------------------------------


TWO = {"a_ref": "console:token", "b_ref": "mounted"}


def approve(*names: str) -> Json:
    return {"action": "approve", "references": list(names)}


ASKED = {
    "a field that the settings do not name": (A, [{**CREDENTIALS, "fields": ["other"]}]),
    "one of two fields that they do not name": (A, [{**CREDENTIALS, "fields": ["token", "x"]}]),
    "a mounted name as a field": (MOUNTED, [{**CREDENTIALS, "fields": ["mounted"]}]),
    "a name too few": (TWO, [approve("console:token")]),
    "a name too many": (TWO, [approve("console:token", "mounted", "more")]),
    "a name otherwise": (A, [approve("token")]),
    "for settings without a name": (PLAIN, [approve("console:token")]),
    "a good step and a bad one": (A, [CREDENTIALS, approve("mounted"), ENABLE]),
}


@pytest.mark.parametrize("name", ASKED)
async def test_what_the_settings_do_not_name_is_not_asked_for(bench: Bench, name: str) -> None:
    config, steps = ASKED[name]
    async with requests(bench) as rig:
        source = await draft(rig, config=config)
        error = await rig.refused("set_up_source", **rig.about(source, steps=steps))
        assert (error["code"], error["field"]) == ("invalid", "steps")
        assert await rig.rows() == 0


async def test_a_name_of_the_platforms_own_is_not_asked_for(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
    async with requests(bench.rebuilt(embeddings_credential_ref="mounted")) as rig:
        about = rig.about(source, steps=[APPROVE_MOUNTED])
        assert (await rig.refused("set_up_source", **about))["code"] == "invalid"
        assert await rig.rows() == 0


async def test_without_a_directory_no_credential_is_asked_for(bench: Bench) -> None:
    async with requests(bench.rebuilt(source_secrets_dir=None)) as rig:
        source = await rig.both.add("draft", A)
        about = rig.about(source, steps=[CREDENTIALS])
        assert (await rig.refused("set_up_source", **about))["code"] == "credential_entry_off"
        assert await rig.rows() == 0


async def test_the_digest_is_compared_when_it_is_asked_for(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        assert not (await rig.both.edit(source, B)).error
        about = rig.about(source, steps=[*ALL])
        assert (await rig.refused("set_up_source", **about))["code"] == "changed"


# --- criterion 4: what a confirmation looks at ----------------------------------------------------


async def test_a_field_that_is_not_stored_is_not_confirmed(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        seen = await rig.read(number)
        assert await refused(rig, seen) == (409, "not_ready")
        assert not (await rig.both.edit(source, B)).error
        assert await refused(rig, seen) == (409, "changed")  # that comes first
    assert await marked(bench.conn, UUID(source["id"]))


@pytest.mark.parametrize("gone", [None, "absent"], ids=["not set", "cannot be read"])
async def test_without_the_directory_nothing_is_confirmed(bench: Bench, gone: str | None) -> None:
    async with requests(bench, performs=False) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
    other = None if gone is None else bench.entered / gone
    async with requests(bench.rebuilt(source_secrets_dir=other), performs=False) as rig:
        seen = await rig.read(number)
        assert await refused(rig, seen) == (409, "credential_entry_off")
    assert await marked(bench.conn, UUID(source["id"]))


@pytest.mark.parametrize("when", ["before the value", "after the value"])
async def test_a_clients_edit_around_the_typing(bench: Bench, when: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        typed = {**shown(await bench.detail(source)), "value": VALUE}
        path = f"/{source['id']}/credentials/token"
        if when == "before the value":
            assert not (await rig.both.edit(source, B)).error
            assert await bench.refused("PUT", path, typed) == (409, "changed", None)
            assert bench.files() == []
            return
        await bench.ok("PUT", path, typed)
        assert (await rig.both.edit(source, B)).error  # only a person changes them now
        await confirm(rig, number)
        assert (await rig.outcome(number))[0] == "done"


async def test_no_client_stores_a_credential(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        before = await bench.everything(), bench.files()
        for body in (json.dumps({**shown(source), "value": VALUE}).encode(), b"not json"):
            path = f"/api/sources/{source['id']}/credentials/token"
            # The client that asks, and the other identity that is enabled.
            for who in IDENTITIES:
                token = f"Bearer {rig.server.token(who)}".encode()
                sent = [(b"authorization", token)]
                answer = await request(
                    rig.server.app, "PUT", path, (), sent, None, body=body, door="mcp"
                )
                assert (answer.status, answer.body) == (403, FORBIDDEN_BODY)
        assert (await bench.everything(), bench.files()) == before


async def test_settings_that_were_changed_and_changed_back(bench: Bench) -> None:
    """Asked for A, changed to B, read, changed back: the page sends what it showed."""
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        assert not (await rig.both.edit(source, B)).error
        seen = await rig.read(number)
        read = seen["source_detail"]
        assert not (await rig.both.edit(await bench.detail(source), A)).error
        typed = {**shown(await bench.detail(source)), "value": VALUE}
        typed |= {"expected_digest": read["settings_digest"], "shown_state": seen["source_state"]}
        path = f"/{source['id']}/credentials/token"
        assert await bench.refused("PUT", path, typed) == (409, "changed", None)
        assert await refused(rig, seen) == (409, "changed")
        assert sent_for(seen)["shown_digest"] == read["settings_digest"]
    assert bench.files() == []
    assert await marked(bench.conn, UUID(source["id"]))


async def test_the_answer_of_the_store_is_of_the_locked_row(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", A)
    read = await bench.detail(source)
    # In the transaction that puts the file in place; the one before it has committed.
    held = Held(monkeypatch, ConsoleCredentials, "done")
    storing = asyncio.create_task(bench.store(read))
    await held.wait(storing)
    editing = asyncio.create_task(bench.edited(read, B))
    await until_a_lock(bench.conn)  # it waits for the row
    held.release()
    answer = await storing
    assert (answer["id"], answer["settings_digest"]) == (source["id"], read["settings_digest"])
    with pytest.raises(AssertionError, match='"changed"'):  # it read what was before the store
        await editing


async def test_an_answer_that_is_lost_after_the_store(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", A)
    body = {**shown(await bench.detail(source)), "value": VALUE}

    def lost(*_: Any, **__: Any) -> Any:
        raise OSError("synthetic")

    with monkeypatch.context() as patched:
        patched.setattr(console_actions.Actions, "told", staticmethod(lost))
        answer = await bench.send("PUT", f"/{source['id']}/credentials/token", body)
        assert answer.status_code == 503
    (reference,) = (await bench.detail(source))["references"]
    assert reference["stored"] is True


# --- criterion 9: who acts ------------------------------------------------------------------------


async def test_each_step_has_its_records(bench: Bench, capture: Records) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await confirmed(rig, source)
        assert (await rig.outcome(number))[0] == "done"
    told = [(r.getMessage(), r.__dict__.get("fields") or {}) for r in capture.records]
    steps = [f for _, f in told if f.get("event") == "step"]
    assert [r["actions"] for r in steps] == [[step["action"]] for step in ALL]
    assert {(r["operator"], r["channel"], r["number"]) for r in steps} == {
        (OPERATOR, "mcp", number)
    }
    writes = [f for message, f in told if message == "console write" and "request" in f]
    assert [(r["action"], r["channel"], r["request"]) for r in writes] == [
        (name, "mcp", number) for name in ("credentials", "approve", "enable")
    ]


async def test_no_step_is_a_persons_act(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    acted: list[tuple[str, bool]] = []
    write = console_actions.Actions.write

    async def noted(self: Any, ask: console_actions.Ask, *args: Any) -> Any:
        if ask.number is not None:
            acted.append((ask.action, ask.person))
        return await write(self, ask, *args)

    monkeypatch.setattr(console_actions.Actions, "write", noted)
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        assert (await rig.outcome(await confirmed(rig, source)))[0] == "done"
    assert acted == [("credentials", False), ("approve", False), ("enable", False)]


# --- criterion 10: stored_at ----------------------------------------------------------------------


async def test_a_request_says_when_a_credential_was_stored(bench: Bench) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config={**A, "other_ref": "mounted"})
        number = await set_up(rig, source, CREDENTIALS)

        async def told() -> dict[str, tuple[bool, str | None]]:
            found = (await rig.get(number))["credentials"]
            return {each["name"]: (each["stored"], each["stored_at"]) for each in found}

        assert (await told())["console:token"] == (False, None)
        await stored(bench, source)
        stored_now, moment = (await told())["console:token"]
        assert stored_now is True
        assert moment is not None
        (path,) = bench.files()
        os.utime(bench.entered / path, ns=(1000, 1000))
        assert (await told())["console:token"] == (True, "1970-01-01T00:00:00.000001Z")
        assert (await told())["mounted"][1] is None


# --- criterion 12: quiet --------------------------------------------------------------------------


@pytest.mark.parametrize("passes", [True, False])
async def test_nothing_of_a_source_is_in_a_record_or_a_code(
    bench: Bench, capture: Records, passes: bool
) -> None:
    value, setting, name, thrown = (canary() for _ in range(4))
    config = {"credential_ref": "console:token", "base_url": f"https://{setting}.example.org"}

    async def fails(_: Source) -> None:
        raise ConnectorError(thrown)

    bench.connector.hook = None if passes else fails
    async with requests(bench) as rig:
        source = await draft(rig, name=name, config=config)
        number = await set_up(rig, source)
        await stored(bench, source, value)
        await confirm(rig, number)
        await rig.outcome(number)
        found = await rig.get(number)
        answers = json.dumps(found)
        assert (await rig.through("PUT", "/api/requests", value.encode()))[0] >= 400
    assert bench.connector.read == [value]  # the control
    records = " ".join(capture.texts)
    assert "operator request" in records
    for text in (value, setting, name, thrown, source["settings_digest"]):
        assert text not in records, text
    codes = json.dumps([found["failed_code"], found["result"]])
    for text in (value, setting, thrown, source["settings_digest"]):
        assert text not in codes, text
    assert value not in answers
    assert value not in json.dumps(await bench.everything(), default=str)


async def test_the_levels_are_those_of_debug(capture: Records) -> None:
    assert logging.getLogger().level == logging.DEBUG


# --- criterion 14: as brain_console ---------------------------------------------------------------


async def test_as_brain_console(tmp_path: Any) -> None:
    with role_set() as roles, granted_database(roles) as url:
        async with await AConn.connect(url, autocommit=True) as owner:
            bench = await make_bench(roles.url(url, Role.CONSOLE), owner, tmp_path)
            async with requests(bench) as rig:
                source = await draft(rig, config=A)
                number = await confirmed(rig, source)
                assert await rig.outcome(number) == ("done", None, [DONE] * 4)
            assert await state_of(bench, source) == (True, True)


async def test_a_row_that_waits_can_be_rejected(bench: Bench) -> None:
    """A credential that was typed stays stored, unapproved."""
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        await stored(bench, source)
        assert (await rig.reject(number))[0] == 200
        assert await says(rig, await rig.read(number)) == (409, "already_decided")
    assert await state_of(bench, source) == (False, False)
    assert len(bench.files()) == 1


async def test_a_row_with_fewer_references_approves_what_the_settings_name(bench: Bench) -> None:
    """The names come from the locked row, never from what was stored with the request."""
    mount(bench)
    source = await bench.add("wiki", TWO)
    await stored(bench, source)
    source = await bench.detail(source)
    number = await confirmed_row(bench, source, approve("mounted"))
    async with requests(bench) as rig:
        assert await rig.outcome(number) == ("done", None, [DONE])
    ((names,),) = await bench.rows("SELECT secret_names FROM source_secret_bindings")
    assert sorted(names) == sorted(["mounted", with_id(source, "token")])
