"""How much a client can leave in the catalog (``docs/work/M13-17.md`` criterion 5): the size of a
draft's settings as the database writes them, how many drafts there may be, and that the console
answers with all of it. Real PostgreSQL. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

import pytest

from brain.config import Settings
from brain.operations import draft_bounds, onboard
from brain.operations.console_settings_policy import stored_settings
from brain.operations.draft_bounds import MAX_DRAFTS, MAX_SETTINGS_BYTES
from tests.operations.console_support import add
from tests.operations.console_write_support import UNKNOWN, Bench, shown
from tests.operations.draft_support import (
    KINDS,
    fill_up,
    largest,
    long_name,
    stored_size,
)
from tests.operations.mcp_write_support import code, doors
from tests.operations.reading_support import Readings
from tests.operations.unconfirmed_support import Held, insert, marked, until_a_lock

pytestmark = pytest.mark.anyio


def larger(config: dict[str, Any]) -> dict[str, Any]:
    """One byte more."""
    return {**config, "pad": config["pad"] + "x"}


# --- the size -------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["zeros", "keys"])
async def test_64_kib_go_in_and_one_byte_more_does_not(bench: Bench, kind: str) -> None:
    async with doors(bench) as both:
        config = await largest(bench.conn, kind)
        assert MAX_SETTINGS_BYTES == 65_536
        more = larger(config)
        assert await stored_size(bench.conn, more) == MAX_SETTINGS_BYTES + 1
        for tool in ("add_source", "check_source"):
            assert await both.refused(tool, **bench.definition("draft", more)) == "too_large"
        assert not (await both.call("check_source", **bench.definition("draft", config))).error
        full = await both.add("draft", config)
        assert full["settings"] == config
        small = await both.add("small", {"a": 1})
        arguments = {"source": small["id"], **both.bench.edit_by_a_client(small, more)}
        before = await both.row(small)
        assert await both.refused("edit_source", **arguments) == "too_large"
        assert await both.row(small) == before
        assert await both.bench.detail(small) == {**small, "settings": {"a": 1}}
        assert await both.refused("check_source", **bench.definition("small", more)) == "too_large"
        assert not (await both.edit(small, config)).error
        # The console has the bound of a request alone.
        await both.bench.edited(await both.bench.detail(small), more, unconfirmed_shown=True)
        await both.bench.add("page", more)


async def test_what_is_too_large_is_refused_before_it_is_written(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request can have four times the bound. Its write and its review are the dear part."""
    async with doors(bench) as both:
        small = await both.add("small", {"a": 1})
        more = {"a": "x" * MAX_SETTINGS_BYTES}
        entry = {"token_ref": "console:token", **more}

        async def never(*_: Any, **__: Any) -> None:
            raise AssertionError("it was written")

        monkeypatch.setattr(onboard, "add", never)
        monkeypatch.setattr(onboard, "update", never)
        for config in (more, entry):
            for tool in ("add_source", "check_source"):
                assert await both.refused(tool, **bench.definition("new", config)) == "too_large"
            assert await both.refused("check_source", **bench.definition("small", config)) == (
                "too_large"
            )
            arguments = {"source": small["id"], **both.bench.edit_by_a_client(small, config)}
            assert await both.refused("edit_source", **arguments) == "too_large"


async def test_the_id_in_a_credentials_name_counts(bench: Bench) -> None:
    """The settings are measured with the name that is stored, which holds the source's id."""
    async with doors(bench) as both:
        config = {"token_ref": "console:token", "pad": ""}
        stored = stored_settings(config, UUID(UNKNOWN))
        assert len(json.dumps(stored)) > len(json.dumps(config))
        left = MAX_SETTINGS_BYTES - await stored_size(bench.conn, stored)
        more = {**config, "pad": "x" * (left + 1)}
        assert await both.refused("add_source", **bench.definition("draft", more)) == "too_large"
        source = await both.add("draft", {**config, "pad": "x" * left})
        size = "SELECT octet_length(config::text) FROM sources WHERE id = %s"
        assert await bench.rows(size, source["id"]) == [(MAX_SETTINGS_BYTES,)]


async def test_what_counts_is_what_the_database_writes(bench: Bench) -> None:
    """A number of the request can be many times longer there: ``1e308`` has 309 digits."""
    async with doors(bench) as both:
        config: dict[str, Any] = {"n": []}
        while len(json.dumps(config)) < 8 * 1024:
            config["n"].append(1e308)
        assert len(json.dumps(config)) < 9 * 1024
        assert await both.refused("add_source", **bench.definition("draft", config)) == "too_large"
        small = await both.add("small", {"a": 1})
        arguments = {"source": small["id"], **both.bench.edit_by_a_client(small, config)}
        assert await both.refused("edit_source", **arguments) == "too_large"
        # And the other way round: what is written with escapes is shorter there.
        text = {"a": "\u00e9" * (MAX_SETTINGS_BYTES // 2 - 20)}
        assert len(json.dumps(text)) > 2 * MAX_SETTINGS_BYTES
        await both.add("escaped", text)
        await both.bench.add("page", config)


async def test_the_schedules_of_a_large_source_can_be_changed(bench: Bench) -> None:
    """Of one whose settings a person made larger: they are written as they are stored."""
    async with doors(bench) as both:
        config = larger(await largest(bench.conn, "zeros"))
        source = await both.bench.add("page", config)
        told = await both.edit(source, source["settings"], schedule="0 * * * *")
        assert not told.error, told.text
        assert json.loads(told.text)["source"]["schedule"] == "0 * * * *"
        checked = bench.definition("page", config, schedule="1 * * * *")
        assert not (await both.call("check_source", **checked)).error


# --- how many -------------------------------------------------------------------------------------


async def drafts(bench: Bench, number: int) -> list[UUID]:
    return [await insert(bench.conn, f"draft{each}", bench.type, {}) for each in range(number)]


async def test_the_twentieth_draft_goes_in_and_no_more(bench: Bench) -> None:
    async with doors(bench) as both:
        found = await drafts(bench, MAX_DRAFTS - 1)
        last = await both.add("last", {"a": 1})
        assert MAX_DRAFTS == 20
        one_more = bench.definition("more")
        for tool in ("add_source", "check_source"):
            assert await both.refused(tool, **one_more) == "too_many_drafts"
        told = json.loads((await both.call("add_source", **one_more)).text)["error"]
        assert told["message"] == (
            "20 sources wait for a person. Confirm or remove them in the console."
        )
        # What takes no place goes through.
        checked = await both.ok("check_source", **bench.definition("last", {"a": 2}))
        assert checked["exists"] is True
        assert not (await both.edit(last, {"a": 2})).error
        await both.bench.add("page")
        await both.bench.ok("POST", "/check", one_more)
        # The stop makes no place; a removal and a confirmation make one each.
        await both.ok("disable_source", source=str(found[0]))
        assert await both.refused("add_source", **one_more) == "too_many_drafts"
        await both.bench.ok("DELETE", f"/{found[0]}")
        await both.add("more")
        assert await both.refused("add_source", **bench.definition("again")) == "too_many_drafts"
        seen_by_the_page = shown(await both.bench.detail({"id": str(found[1])}))
        await both.bench.ok("POST", f"/{found[1]}/enable", seen_by_the_page)
        assert not await marked(bench.conn, found[1])
        await both.add("again")
        assert await both.refused("add_source", **bench.definition("x")) == "too_many_drafts"
    async with doors(bench) as both:  # the console's process has begun anew
        assert await both.refused("add_source", **bench.definition("x")) == "too_many_drafts"


async def test_two_at_once_for_the_last_place(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with doors(bench, turns=False) as both:
        await drafts(bench, MAX_DRAFTS - 1)
        held = Held(monkeypatch, draft_bounds, "room_for_one")
        first = asyncio.create_task(both.call("add_source", **bench.definition("first")))
        await held.wait(first)  # it has counted, and has not committed
        second = asyncio.create_task(both.call("add_source", **bench.definition("second")))
        await until_a_lock(bench.conn)
        held.release()
        assert not (await first).error
        assert code(await second) == "too_many_drafts"
        assert await bench.rows("SELECT count(*) FROM sources") == [(MAX_DRAFTS,)]


async def test_a_name_that_is_taken_is_refused_as_ever(bench: Bench) -> None:
    async with doors(bench) as both:
        await both.bench.add("page")
        await both.add("draft")
        for name in ("page", "draft"):
            taken = bench.definition(name, {"a": 1})
            assert await both.refused("add_source", **taken) == "name_taken"


# --- the worst that is left -----------------------------------------------------------------------


def test_the_default_time_limit_is_the_one_that_was_measured_with() -> None:
    assert Settings.model_fields["operator_timeout_seconds"].default == 10


@pytest.mark.parametrize("kind", KINDS)
async def test_the_console_answers_with_all_bounds_used_up(bench: Bench, kind: str) -> None:
    """With the longest time limit that the setting takes. That the answers come within the default
    one is measured by hand, in the pull request (amendment 8, point 7): a test must not depend on
    the speed of the machine."""
    config = await largest(bench.conn, kind)
    found = await fill_up(bench, config)
    async with doors(bench) as both:
        listed = (await both.bench.ok("GET", ""))["sources"]
        assert sum(each["unconfirmed"] and each["state"] != "removed" for each in listed) == 20
        assert not (await both.call("list_sources")).error
        source = str(found[0])
        for tool in ("get_source", "disable_source"):
            told = await both.call(tool, source=source)
            assert not told.error, told.text
            assert len(told.text.encode()) < 2_500_000
            shown = json.loads(told.text)["source"]
            if tool == "disable_source":  # nothing of the settings
                assert shown == {"id": source, "name": long_name(0), "state": "draft"}
                continue
            assert (shown["name"], shown["settings"]) == (long_name(0), config)
            used = {each["name"]: each["use"] for each in shown["review"]["credentials"]}
            assert len(used) == (64 if kind == "names" else 1)
            assert "first" not in used.values()
        assert await both.refused("add_source", **bench.definition("x")) == "too_many_drafts"
        # A person removes them, and the client can add again.
        if kind == "zeros":
            for each in found:
                await both.bench.ok("DELETE", f"/{each}")
            await both.add("more", config)


async def test_the_settings_that_are_read_are_the_drafts(bench: Bench) -> None:
    """Counted as in ``test_console_reading.py``: 20 times 64 KiB for the list, once for one."""
    readings = Readings(bench.url)
    async with doors(bench, connections=readings.connections) as both:
        source = {}
        for number in range(MAX_DRAFTS):
            start = {"mark": f"draft-{number}"}
            left = MAX_SETTINGS_BYTES - await stored_size(bench.conn, {**start, "pad": ""})
            source = await both.add(f"draft-{number}", {**start, "pad": "x" * left})
            await add(
                bench.conn, f"gone-{number}", config={"mark": f"gone-{number}"}, enabled=False
            )
        await bench.conn.execute("UPDATE sources SET removed_at = now() WHERE NOT unconfirmed")
        readings.clear()
        await both.ok("list_sources")
        assert sum(size for _, size in readings.seen) == 1_310_720
        read = {(source["name"], MAX_SETTINGS_BYTES)}
        for tool, wanted in (("get_source", read), ("disable_source", set())):
            readings.clear()
            await both.one(tool, source)
            assert set(readings.seen) == wanted, tool
