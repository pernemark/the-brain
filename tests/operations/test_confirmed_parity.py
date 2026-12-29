"""What is done by a confirmed request is what the console or the command does
(``docs/work/M13-25.md`` criteria 1, 4 and 6): the same rows and audit records, nothing recorded
when the commit fails, and nothing done when the source changed on the way. Real PostgreSQL,
synthetic data.

Mutations: the record written before the commit; the digest not compared at the click or at the
step; the review of the settings of now."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.operations import identity_commands, request_steps_setup, retire_commands
from tests.operations.confirmed_support import (
    HELPER,
    NAMES,
    asked,
    carried,
    collection,
    confirmed,
    identity,
    retired,
)
from tests.operations.console_write_support import ENTERED
from tests.operations.request_tool_support import Bench, Json, Rig, requests

pytestmark = pytest.mark.anyio

OLD = {"base_url": "https://a.example.org"}
NEW = {"base_url": "https://b.example.org"}
# What says who asked, and which rows: not part of what was done.
OWN = ("channel", "request", "source_id", "collection_id", "operator", "request_id")
AUDITED = (
    "brain.operations.retire",
    "brain.operations.operator_identity",
)


def records(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (
            each.name,
            each.getMessage(),
            {k: v for k, v in getattr(each, "fields", {}).items() if k not in OWN},
        )
        for each in caplog.records
        if each.name in AUDITED
    ]


async def sent_in(rig: Rig, source: Json, how: str) -> int:
    if how == "edit":
        told = await rig.both.edit(source, NEW)
        assert not told.error, told.text
        return int((await rig.ok("list_requests"))["requests"][0]["number"])
    if how == "remove":
        return await asked(rig, "remove_source", source)
    await collection(rig.bench, source)
    return await asked(rig, f"{how}_collection", source, collection="A")


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["retire", "reinstate"])
async def test_a_collection_as_by_the_command(
    bench: Bench, how: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with requests(bench) as rig:
        by_hand, by_request = await bench.add("one", OLD), await bench.add("two", OLD)
        for source in (by_hand, by_request):
            await collection(bench, source)
        async with await bench.connection() as conn:
            if how == "reinstate":
                for name in ("one", "two"):
                    await retire_commands.retire(conn, name, "A")
            caplog.set_level(logging.INFO)
            caplog.clear()
            await getattr(retire_commands, how)(conn, "one", "A")
        expected = records(caplog)
        caplog.clear()
        await carried(rig, await asked(rig, f"{how}_collection", by_request, collection="A"))
        assert records(caplog) == expected
        assert len(expected) == 1
        assert await retired(bench, by_hand) is await retired(bench, by_request)


async def test_the_switches_as_by_the_command(
    bench: Bench, caplog: pytest.LogCaptureFixture
) -> None:
    async with requests(bench, operator_identities=[*NAMES, "other"]) as rig:
        caplog.set_level(logging.INFO)
        listed = [*NAMES, "other"]
        for action in ("add", "disable", "enable"):
            caplog.clear()
            async with await bench.connection() as conn:
                if action == "disable":
                    await identity_commands.disable(conn, "other")
                else:
                    await getattr(identity_commands, action)(conn, "other", listed)
            expected = records(caplog)
            caplog.clear()
            await carried(rig, await asked(rig, "change_operator", name=HELPER, action=action))
            assert records(caplog) == expected, action
            assert await identity(bench, "other") is await identity(bench, HELPER)
        ((one,), (two,)) = await bench.rows(
            "SELECT (description, enabled)::text FROM service_identities "
            "WHERE name IN (%s, 'other') ORDER BY name",
            HELPER,
        )
        assert one == two


FAILS = """
CREATE OR REPLACE FUNCTION synthetic_no() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION 'synthetic'; END $$;
CREATE CONSTRAINT TRIGGER synthetic_commit AFTER UPDATE ON {table}
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN (OLD.{column} IS DISTINCT FROM NEW.{column}) EXECUTE FUNCTION synthetic_no();
"""


@pytest.mark.parametrize("what", ["retire", "disable"])
async def test_a_commit_that_fails_records_nothing(
    bench: Bench, what: str, caplog: pytest.LogCaptureFixture
) -> None:
    table, column = (
        ("collections", "retired_at")
        if what == "retire"
        else (
            "service_identities",
            "enabled",
        )
    )
    async with requests(bench, performs=False, operator_identities=NAMES) as rig:
        source = await bench.add("wiki", OLD)
        await collection(bench, source)
        async with await bench.connection() as conn:
            await identity_commands.add(conn, HELPER, NAMES)
        if what == "retire":
            number = await asked(rig, "retire_collection", source, collection="A")
        else:
            number = await asked(rig, "change_operator", name=HELPER, action="disable")
        await confirmed(rig, number)
    await bench.conn.execute(FAILS.format(table=table, column=column))
    caplog.set_level(logging.INFO)
    caplog.clear()
    async with requests(bench, operator_identities=NAMES) as rig:
        state, _, _ = await rig.outcome(number)
        assert state != "done"
    done = ("collection retired", "operator identity disabled")
    assert [each for each in records(caplog) if each[1] in done] == []
    assert not await retired(bench, source)
    assert await identity(bench) is True


# --- criterion 4: what is shown is what is done ---------------------------------------------------


@pytest.mark.parametrize("how", ["edit", "remove", "retire", "reinstate"])
@pytest.mark.parametrize("when", ["confirmation", "step"])
async def test_settings_that_change_on_the_way(bench: Bench, how: str, when: str) -> None:
    async with requests(bench, performs=False) as rig:
        source = await bench.add("wiki", OLD)
        number = await sent_in(rig, source, how)
        seen = await rig.read(number)
        if when == "step":
            assert (await rig.confirm(seen))[0] == 202
        other = {"base_url": "https://c.example.org"}
        now = await bench.edited(source, other)
        if when == "confirmation":
            status, error = await rig.confirm(seen)
            assert (status, error["code"]) == (409, "changed")
            assert (await rig.get(number))["state"] == "waiting"
    if when == "step":
        async with requests(bench) as rig:
            assert await rig.outcome(number) == ("failed", "changed", [("failed", "changed")])
    assert await bench.detail(source) == await bench.detail(now)


def before_the_step(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[object]]
) -> None:
    """Commit ``change`` once, when the step of the request has begun and has read nothing."""
    real, todo = request_steps_setup.carried, [change]

    async def carried_after(*args: Any) -> Any:
        while todo:
            await todo.pop()()
        return await real(*args)

    monkeypatch.setattr("brain.operations.request_source_steps.carried", carried_after)


@pytest.mark.parametrize("how", ["edit", "remove"])
async def test_settings_that_change_directly_before_the_step_reads_them(
    bench: Bench, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with requests(bench, performs=False) as rig:
        source = await bench.add("wiki", OLD)
        number = await sent_in(rig, source, how)
        await confirmed(rig, number)
    other = {"base_url": "https://c.example.org"}
    before_the_step(monkeypatch, lambda: bench.edited(source, other))
    async with requests(bench) as rig:
        state, _, _ = await rig.outcome(number)
        found = await bench.detail(source)
        assert (state, found["settings"], found["state"] != "removed") == ("failed", other, True)


WIKI = {"base_url": "https://wiki.example.org", "token_ref": "console:token"}


@pytest.mark.parametrize(
    "wanted",
    [{**WIKI, "key_ref": "console:key"}, {**WIKI, "token_ref": "placed"}],
    ids=["another credential", "a mounted file"],
)
async def test_the_review_is_that_of_the_proposed_settings(bench: Bench, wanted: Json) -> None:
    async with requests(bench) as rig:
        source = await bench.add("wiki", WIKI)
        now = (await bench.detail(source))["review"]
        told = await rig.both.edit(source, wanted)
        assert not told.error, told.text
        number = (await rig.ok("list_requests"))["requests"][0]["number"]
        shown = (await rig.read(number))["proposed"]["review"]
        await carried(rig, number)
        assert shown == (await bench.detail(source))["review"]
        assert shown != now


ROW = """SELECT replace(s.config::text, replace(s.id::text, '-', ''), 'ID'),
    s.schedule, s.reconcile_schedule, s.enabled, s.unconfirmed,
    s.removed_at IS NULL,
    (SELECT count(*) FROM source_secret_bindings b WHERE b.source_id = s.id)
FROM sources s WHERE s.name = %s"""


@pytest.mark.parametrize("how", ["edit", "remove"])
async def test_an_edit_and_a_removal_as_in_the_console(
    bench: Bench, how: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with requests(bench) as rig:
        by_hand = await bench.ready("one", ENTERED)
        by_request = await bench.ready("two", ENTERED)
        caplog.set_level(logging.INFO)
        caplog.clear()
        if how == "edit":
            await bench.edited(by_hand, {**ENTERED, "n": 1})
        else:
            await bench.ok("DELETE", f"/{by_hand['id']}")
        expected = acts(caplog)
        if how == "edit":
            told = await rig.both.edit(by_request, {**ENTERED, "n": 1})
            assert not told.error, told.text
            number = json.loads(told.text)["request"]["number"]
        else:
            number = await asked(rig, "remove_source", by_request)
        caplog.clear()
        await carried(rig, number)
        assert acts(caplog) == expected
        assert expected
        assert await bench.rows(ROW, "one") == await bench.rows(ROW, "two")
        kept = [
            sorted(each.name.split(".", 1)[-1] for each in bench.entered.glob(f"*{source['id']}*"))
            for source in (by_hand, by_request)
        ]
        assert len(kept[0]) == len(kept[1])


def acts(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """What is recorded of an act on a source: not who asked for it and how."""
    return [
        (each.name, each.getMessage())
        for each in caplog.records
        if each.name.startswith(("brain.operations.onboard", "brain.core.source_secret"))
    ]
