"""The tools that write, over ``/mcp`` against the real app and PostgreSQL (``docs/work/M13-17.md``
criteria 1, 2 and 6): each gives what the console's own request gives, a new source is a draft, and
who may change what. Synthetic data only."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

import pytest

from tests.operations.console_support import LIST, own
from tests.operations.console_write_support import ENTERED, UNKNOWN, VALUE, Bench
from tests.operations.mcp_write_support import WRITES, Doors, code, doors
from tests.operations.unconfirmed_support import insert, marked

pytestmark = pytest.mark.anyio

CANARY = "canary-7f3a"
CONFIGS: dict[str, dict[str, Any]] = {
    "none": {"url": "https://a.invalid", "n": [1, True, None]},
    "one": {"token_ref": "console:token"},
    "two": {"token_ref": "console:token", "more": {"key_ref": "console:key"}},
}
DIFFER = ("id", "name", "unconfirmed", "settings_digest", "source_state", "last_sync", "runs")


def alike(answer: dict[str, Any]) -> dict[str, Any]:
    """The answer without what differs between two sources that were made alike."""
    source = {key: value for key, value in answer["source"].items() if key not in DIFFER}
    return {**{key: value for key, value in answer.items() if key != "now"}, "source": source}


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", CONFIGS)
async def test_each_tool_gives_what_the_console_gives(bench: Bench, kind: str) -> None:
    config = CONFIGS[kind]
    async with doors(bench) as both:
        crons = {"schedule": "0 * * * *", "reconcile_schedule": None}
        before = await bench.everything(), bench.files()
        checked = await both.ok("check_source", **bench.definition("tool", config, **crons))
        assert (await bench.everything(), bench.files()) == before
        assert checked == {
            **(await both.bench.ok("POST", "/check", bench.definition("tool", config, **crons))),
            "now": checked["now"],
        }
        assert checked["exists"] is False
        given = await both.ok("add_source", **bench.definition("tool", config, **crons))
        asked = await both.bench.ok("POST", "", bench.definition("page", config, **crons))
        tool, page = given["source"], asked["source"]
        assert alike(given) == alike(asked)
        assert (tool["state"], tool["unconfirmed"], page["unconfirmed"]) == ("draft", True, False)
        assert tool["settings"] == config

        other = {**config, "n": 2}
        told = await both.ok(
            "edit_source", source=tool["id"], **both.bench.edit_by_a_client(tool, other)
        )
        asked = await both.bench.ok("PUT", f"/{page['id']}", both.bench.edit(page, other))
        assert alike(told) == alike(asked)
        assert (told["source"]["unconfirmed"], told["source"]["settings"]) == (True, other)

        await bench.conn.execute("UPDATE sources SET enabled = true")
        told = await both.one("sync_source", tool)
        asked = await both.bench.ok("POST", f"/{page['id']}/sync", {})
        assert told == {**asked, "now": told["now"]}
        assert told["queued"] is True
        assert (await both.one("sync_source", tool))["queued"] is False
        for _ in range(2):  # the one tool that answers less than the page gets (amendment 8)
            told = await both.one("disable_source", tool)
            asked = await both.bench.ok("POST", f"/{page['id']}/disable", {})
            state = asked["source"]["state"]
            assert told["source"] == {"id": tool["id"], "name": "tool", "state": state}
            assert (set(told), state) == ({"now", "source"}, "draft")
        for _ in range(2):
            told = await both.one("unapprove_source", tool)
            asked = await both.bench.ok("POST", f"/{page['id']}/unapprove", {})
            assert alike(told) == alike(asked)
            assert (told["source"]["state"], told["source"]["unconfirmed"]) == ("draft", True)
        shown = await both.ok("get_source", source=tool["id"])
        assert shown == {**told, "now": shown["now"]}


async def test_an_approval_is_taken_away_and_the_value_stays(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.bench.ready(on=True)
        assert (source["credential_state"], await bench.job_reads(source)) == ("ready", VALUE)
        told = (await both.one("unapprove_source", source))["source"]
        assert (told["credential_state"], told["state"]) == ("unapproved", source["state"])
        assert await bench.job_reads(source) is None
        assert bench.files() == [own(UUID(source["id"]))]
        assert (await both.one("unapprove_source", source))["source"] == told
        await both.bench.approve(told)
        assert await bench.job_reads(source) == VALUE


async def test_what_the_tools_refuse_changes_nothing(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.add("draft", {"a": 1})
        gone = await both.bench.add("gone")
        await both.bench.ok("DELETE", f"/{gone['id']}")
        new = bench.definition("x", {"token_ref": "console:token"})
        for wrong, expected in (
            ({"connector_type": "none"}, "invalid"),
            ({"schedule": "* *"}, "invalid"),
            ({"settings": {"token_ref": "console:"}}, "invalid"),
            ({"name": "gone"}, "name_taken"),
        ):
            for name in ("add_source", "check_source"):
                assert await both.refused(name, **{**new, **wrong}) == expected, (name, wrong)
        assert await both.refused("add_source", **{**new, "name": "draft"}) == "name_taken"
        edit = both.bench.edit_by_a_client(source, {"a": 2})
        stale = {**edit, "expected_digest": "0" * 64}
        assert await both.refused("edit_source", source=source["id"], **stale) == "changed"
        assert await both.refused("sync_source", source=source["id"]) == "not_on"
        for name in WRITES[1:]:
            more = edit if name == "edit_source" else {}
            for source_id, expected in ((UNKNOWN, "not_found"), (gone["id"], "removed")):
                assert await both.refused(name, source=source_id, **more) == expected, name


async def test_only_what_a_client_adds_is_a_draft(bench: Bench) -> None:
    """Also with two writes for a ``console:`` name."""
    async with doors(bench) as both:
        for number, config in enumerate(CONFIGS.values()):
            drafted = await both.add(f"tool{number}", config)
            added = await both.bench.add(f"page{number}", config)
            assert await marked(bench.conn, UUID(drafted["id"]))
            assert not await marked(bench.conn, UUID(added["id"]))
        listed = {
            each["name"]: each["unconfirmed"] for each in (await both.ok("list_sources"))["sources"]
        }
        assert listed == {
            **{f"tool{n}": True for n in range(3)},
            **{f"page{n}": False for n in range(3)},
        }


# --- criterion 2 ----------------------------------------------------------------------------------

STATES = ("draft", "on", "off", "off, unapproved")


async def in_state(both: Doors, state: str, *, unconfirmed: bool) -> dict[str, Any]:
    """A source with a credential that was approved, in ``state``, with or without the mark."""
    conn = both.bench.conn
    source = await both.bench.ready(config={**ENTERED, "n": 1}, on=state != "draft")
    if state != "draft":  # it has synced once: one that never has is a draft
        await conn.execute(
            "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status) "
            "VALUES (%s, 'backfill', now(), now(), 'succeeded')",
            (source["id"],),
        )
    if state.startswith("off"):
        await both.one("disable_source", source)
    if state == "off, unapproved":
        await both.one("unapprove_source", source)
    if unconfirmed:  # no way that there is: the trigger refuses it to every role
        await conn.execute("SET session_replication_role = replica")
        await conn.execute("UPDATE sources SET unconfirmed = true")
        await conn.execute("SET session_replication_role = origin")
    return await both.bench.detail(source)


OTHERS: list[Any] = [
    {**ENTERED, "n": True},
    {**ENTERED, "n": 1.0},
    {**ENTERED, "n": 1, "x": None},
    {"token_ref": "console:other", "n": 1},
]


@pytest.mark.parametrize("unconfirmed", [True, False])
@pytest.mark.parametrize("state", STATES)
async def test_the_settings_change_only_while_nobody_has_confirmed_them(
    bench: Bench, state: str, unconfirmed: bool
) -> None:
    async with doors(bench) as both:
        source = await in_state(both, state, unconfirmed=unconfirmed)
        assert source["state"] == state.partition(",")[0]
        for wanted in OTHERS:
            before = await both.row(source)
            told = await both.edit(source, wanted, schedule="1 * * * *")
            if unconfirmed:
                assert not told.error, told.text
                source = json.loads(told.text)["source"]
                assert json.dumps(source["settings"], sort_keys=True) == json.dumps(
                    wanted, sort_keys=True
                )
                assert source["unconfirmed"] is True
            else:  # asked for as a request: the next ones find it waiting (M13-25 decision 2)
                answer = json.loads(told.text)
                first = wanted is OTHERS[0]
                assert first is ("request" in answer), told.text
                if not first:
                    assert answer["error"]["code"] == "already_waiting", told.text
                assert await both.row(source) == before
        assert await marked(bench.conn, UUID(source["id"])) is unconfirmed
        for wanted in OTHERS[:2] if unconfirmed else OTHERS:  # the control: the console's door
            source = await both.bench.edited(source, wanted, unconfirmed_shown=True)
            assert json.dumps(source["settings"], sort_keys=True) == json.dumps(
                wanted, sort_keys=True
            )


@pytest.mark.parametrize("state", STATES)
async def test_the_schedules_alone_are_not_what_a_person_confirms(bench: Bench, state: str) -> None:
    async with doors(bench) as both:
        source = await in_state(both, state, unconfirmed=False)
        backwards = dict(reversed(source["settings"].items()))
        assert list(backwards) != list(source["settings"])
        for crons in (
            {"schedule": "5 * * * *", "reconcile_schedule": "0 1 * * *"},
            {"schedule": None, "reconcile_schedule": None},
        ):
            told = await both.edit(source, backwards, **crons)
            assert not told.error, told.text
            changed = json.loads(told.text)["source"]
            assert {key: changed[key] for key in crons} == crons
            same = ("state", "settings", "credential_state", "unconfirmed", "references")
            assert {key: changed[key] for key in same} == {key: source[key] for key in same}
            source = changed
        assert (source["credential_state"] == "ready") is (state != "off, unapproved")


async def test_the_way_round_is_closed(bench: Bench) -> None:
    """A client can switch it off and take the approval away: the settings stay a person's."""
    async with doors(bench) as both:
        source = await both.bench.ready(on=True)
        other = {**ENTERED, "url": "https://b.invalid"}
        assert "request" in json.loads((await both.edit(source, other)).text)
        await both.one("disable_source", source)
        source = await both.bench.detail(source)
        assert code(await both.edit(source, other)) == "already_waiting"
        source = (await both.one("unapprove_source", source))["source"]
        before = await both.row(source)
        assert code(await both.edit(source, other)) == "already_waiting"
        assert await both.row(source) == before
        named = bench.definition("wiki", other)  # nor by a second source of the name
        assert await both.refused("add_source", **named) == "name_taken"


async def test_what_is_compared_is_what_is_stored(bench: Bench) -> None:
    """The settings as ``get_source`` shows them name a credential in another way than the row."""
    async with doors(bench) as both:
        source = await both.bench.add(config=CONFIGS["two"])
        stored = await bench.rows("SELECT config FROM sources")
        assert "console:" not in json.dumps(stored)
        assert not (await both.edit(source, source["settings"], schedule="0 0 * * *")).error
        assert await bench.rows("SELECT config FROM sources") == stored


# --- criterion 6 ----------------------------------------------------------------------------------


async def test_the_records_name_the_door_and_the_source_and_nothing_else(
    bench: Bench, caplog: pytest.LogCaptureFixture
) -> None:
    config = {**ENTERED, "url": f"https://{CANARY}.invalid", "note": CANARY}
    async with doors(bench) as both:
        caplog.set_level(logging.DEBUG)
        source = await both.add(CANARY, config, schedule="7 3 * * *")
        source_id = source["id"]
        await both.edit(source, {**config, "n": 1})
        for tool in WRITES[2:]:
            await both.call(tool, source=source_id)
        await both.call("check_source", **bench.definition(f"{CANARY}2", config))
        await both.call("add_source", **bench.definition(CANARY, config))
        await both.call("edit_source", source=source_id, settings=CANARY)
        await both.call("disable_source", source=CANARY)
        page = await both.bench.add("page", config)
    calls = [each.__dict__["fields"] for each in caplog.records if each.msg == "tool call"]
    about = {"source_id": source_id}
    assert calls == [
        {"channel": "mcp", "tool": tool, "outcome": outcome, **more}
        for tool, outcome, more in (
            ("add_source", "ok", about),
            ("edit_source", "ok", about),
            ("disable_source", "ok", about),
            ("sync_source", "error", about),
            ("unapprove_source", "ok", about),
            ("check_source", "ok", {}),
            ("add_source", "error", {}),
            ("edit_source", "invalid", {}),
            ("disable_source", "invalid", {}),
        )
    ]
    written = [
        (each.msg, each.__dict__["fields"])
        for each in caplog.records
        if str(each.msg).startswith("console write")
    ]
    assert [(text, fields["action"], fields["channel"]) for text, fields in written] == [
        ("console write", "add", "mcp"),
        ("console write", "edit", "mcp"),
        ("console write", "disable", "mcp"),
        ("console write refused", "sync", "mcp"),
        ("console write", "unapprove", "mcp"),
        ("console write refused", "add", "mcp"),
        ("console write", "add", "console"),
    ]
    assert written[-1][1]["source_id"] == page["id"]
    secret = (CANARY, source["settings_digest"], "7 3 * * *")
    for record in caplog.records:
        shown = f"{record.getMessage()} {vars(record)}"
        assert not [each for each in secret if each in shown], record.msg


async def test_no_tool_calls_a_connector(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.add(config={"url": "https://a.invalid"})
        await both.edit(source, {"url": "https://b.invalid"})
        for tool in WRITES[2:]:
            await both.call(tool, source=source["id"])
        await both.call("check_source", **bench.definition("x", {"url": "https://c.invalid"}))
        assert {each.path for each in both.server.asked} > {LIST, f"{LIST}/check"}
    assert bench.connector.sources == []


async def test_a_draft_is_the_one_that_the_tests_of_the_mark_insert(bench: Bench) -> None:
    async with doors(bench) as both:
        config = {"url": "https://a.invalid"}
        added = await both.add("one", config)
        source_id = await insert(bench.conn, "two", bench.type, config)
        other = await both.bench.detail({"id": str(source_id)})
        assert alike({"source": added}) == alike({"source": other})
        assert added["unconfirmed"] is other["unconfirmed"] is True
