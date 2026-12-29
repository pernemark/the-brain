"""``edit_source`` against the acts of a person (``docs/work/M13-17.md`` criterion 3): with two
connections and barriers, by the tool itself. What was confirmed is what the person was shown, and
no tool takes the mark away. Real PostgreSQL and a real directory. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

import pytest

from brain.core.connector_api import Source
from brain.operations import credential_uses
from brain.operations.console_actions import Actions
from tests.operations.console_write_support import ENTERED, Bench
from tests.operations.mcp_write_support import WRITES, Doors, code, doors
from tests.operations.test_unconfirmed_console import ACTS, EACH, A, B, built_for, do, draft, state
from tests.operations.unconfirmed_support import Held, marked, until_a_lock

pytestmark = pytest.mark.anyio


async def edit(both: Doors, source: dict[str, Any]) -> str:
    """The client writes address B in the place of A: the code of a refusal, ``asked`` when a
    person was asked instead (``docs/work/M13-25.md`` decision 2), else empty. What was asked is
    taken back, so that the next edit asks anew."""
    told = await both.edit(source, {**source["settings"], "url": B})
    if told.error:
        return code(told)
    answer = json.loads(told.text)
    if "request" not in answer:
        return ""
    await both.ok("withdraw_request", number=answer["request"]["number"])
    return "asked"


@EACH
async def test_an_edit_that_commits_first_makes_the_act_changed(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    act = ACTS[name]
    async with doors(bench) as both:
        source = await draft(both.bench, act)
        source_id = UUID(source["id"])
        held = Held(monkeypatch, Actions, "done")
        editing = asyncio.create_task(edit(both, source))
        await held.wait(editing)  # it has written and holds the row lock
        doing = asyncio.create_task(do(both.bench, act, source))
        await until_a_lock(bench.conn)
        held.release()
        assert await editing == ""
        status, body = await doing
        assert (status, body["error"]["code"]) == (409, "changed")
        assert await state(both.bench, source_id) == (B, False, False, [])
        assert bench.connector.sources == []
        assert await marked(bench.conn, source_id)


@EACH
async def test_an_edit_that_waits_for_the_act_needs_a_person(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    act = ACTS[name]
    async with doors(bench) as both:
        source = await draft(both.bench, act)
        source_id = UUID(source["id"])
        held = Held(monkeypatch, *act.held)
        doing = asyncio.create_task(do(both.bench, act, source))
        await held.wait(doing)
        editing = asyncio.create_task(edit(both, source))
        await until_a_lock(bench.conn)
        held.release()
        status, body = await doing
        assert status == 200, body
        # The person's own edit gave the settings another digest: that is looked at first.
        assert await editing == ("changed" if name == "edit" else "asked")
        assert (await state(both.bench, source_id))[0] == A
        assert not await marked(bench.conn, source_id)
        assert await edit(both, await both.bench.detail(source)) == "asked"


async def test_an_edit_while_the_connector_works_needs_a_person(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await draft(both.bench, ACTS["test"])
        told: list[str] = []

        async def look(_: Source) -> None:
            told.append(await edit(both, source))

        bench.connector.hook = look
        status, body = await do(both.bench, ACTS["test"], source)
        assert (status, body["report"]["passed"]) == (200, True)
        assert (told, built_for(bench)) == (["asked"], [A])
        assert (await both.bench.detail(source))["settings"] == source["settings"]


@EACH
async def test_after_an_act_the_settings_are_a_persons_for_good(bench: Bench, name: str) -> None:
    act = ACTS[name]
    async with doors(bench) as both:
        source = await draft(both.bench, act)
        assert await edit(both, source) == ""  # the control: until then they are not
        source = await both.bench.edited(
            await both.bench.detail(source), source["settings"], unconfirmed_shown=True
        )
        source = await draft_again(both, source)
        status, body = await do(both.bench, act, source)
        assert status == 200, body
        for tool in ("disable_source", "unapprove_source"):
            assert await edit(both, await both.bench.detail(source)) == "asked"
            await both.one(tool, source)
        assert await edit(both, await both.bench.detail(source)) == "asked"
        assert (await state(both.bench, UUID(source["id"])))[0] == A


async def draft_again(both: Doors, source: dict[str, Any]) -> dict[str, Any]:
    """The mark, which the person's edit has taken away, as it was: the trigger refuses it."""
    conn = both.bench.conn
    await conn.execute("SET session_replication_role = replica")
    await conn.execute("UPDATE sources SET unconfirmed = true WHERE id = %s", (source["id"],))
    await conn.execute("SET session_replication_role = origin")
    return await both.bench.detail(source)


async def test_no_tool_takes_the_mark_away(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.add("draft", ENTERED)
        source_id = UUID(source["id"])
        for config in ({**ENTERED, "n": 1}, {**ENTERED, "n": 1}, ENTERED):
            assert not (await both.edit(source, config, schedule="0 * * * *")).error
            assert await marked(bench.conn, source_id)
            source = await both.bench.detail(source)
        for tool in WRITES[2:]:
            await both.call(tool, source=source["id"])
            assert await marked(bench.conn, source_id), tool
        await bench.conn.execute("UPDATE sources SET enabled = true")
        for tool in ("sync_source", "disable_source", "unapprove_source"):
            assert not (await both.call(tool, source=source["id"])).error
            assert await marked(bench.conn, source_id), tool
        for name in ("draft", "other"):
            assert not (await both.call("check_source", **bench.definition(name, {}))).error
        assert await marked(bench.conn, source_id)


async def test_the_edit_is_decided_on_the_locked_row(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark goes between the first look at the row and its lock, with the same settings."""
    async with doors(bench) as both:
        source = await draft(both.bench, ACTS["enable"])
        source_id = UUID(source["id"])
        async with bench.conn.transaction():
            await bench.conn.execute("SELECT 1 FROM sources WHERE id = %s FOR UPDATE", (source_id,))
            editing = asyncio.create_task(edit(both, source))
            async with await bench.connection() as sees:
                await until_a_lock(sees)
            await bench.conn.execute(
                "UPDATE sources SET unconfirmed = false WHERE id = %s", (source_id,)
            )
        assert await editing == "asked"


# --- a check holds nobody back --------------------------------------------------------------------


async def test_nobody_waits_for_the_review_of_a_check(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Amendment 7, point 6: it comes behind the rollback of the trial write, and is about the
    settings that were asked for, whatever becomes of the source meanwhile."""
    async with doors(bench, turns=False) as both:
        config = {"token_ref": "placed", "url": A}
        source = await both.bench.add("wiki", config)
        source = await both.bench.approve(source, "placed")
        await bench.conn.execute("UPDATE sources SET enabled = true")
        held = Held(monkeypatch, credential_uses, "other_users")  # the slow part
        checking = asyncio.create_task(
            both.call("check_source", **bench.definition("wiki", {**config, "url": B}))
        )
        await held.wait(checking)
        stopped = await both.one("disable_source", source)
        assert stopped["source"]["state"] == "draft"
        detail = await both.bench.detail(source)
        await both.bench.edited(detail, {"token_ref": "other", "url": "https://c.invalid"})
        await both.add("draft")  # nor does it hold the places of the drafts
        assert not checking.done()
        held.release()
        told = await checking
    assert not told.error, told.text
    found = json.loads(told.text)
    assert (found["exists"], found["references"]) == (True, ["placed"])
    (credential,) = found["review"]["credentials"]
    assert (credential["name"], credential["use"]) == ("placed", "changed")
