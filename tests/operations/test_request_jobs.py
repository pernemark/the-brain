"""The index, the purge and the bucket from the tool to the result (``docs/work/M13-33.md``
criteria 1 to 6): the console's app with both doors, and the parts of the worker and of the runner
that carry out what is asked for, over one database, object store and OpenSearch. A person confirms
the three that need one. Synthetic data only.

Mutations: a removed source taken; a purge that can be confirmed without a count, at ``GET`` or at
``confirm``; the report of a count that failed shown as the last one."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core import content_check, operator_request_loop, operator_request_process
from brain.core.operator_request_policy import RUNNER, WORKER
from brain.core.operator_request_process import Own
from brain.operations import purge, runner_steps
from brain.worker import request_steps
from tests.console import request_contract as contract
from tests.core.operator_request_support import put, update
from tests.operations.purge_support import CANARY, PurgeWorld, purge_world
from tests.operations.request_tool_support import REQUESTS, Bench, Json, Rig, requests
from tests.operations.test_purge_command import due
from tests.operations.test_request_confirm import aged, with_a_clock

pytestmark = pytest.mark.anyio

BOUND = 120.0
CONSOLE_WINDOW = 7 * 86_400
WINDOW = 30 * 86_400
REBUILD = {"lock_wait_seconds": 60, "grace_seconds": 0}
REPAIR = {"allow_missing": False, "allow_unknown": False}
NOT_COUNTED = (
    "Nobody has counted in the last 24 hours what this would remove. Ask for a count first."
)
# Each direct tool with its arguments, and each that a person confirms.
DIRECT = ("check_index", "count_purge", "check_content_store", "ensure_bucket")
CONFIRMED: dict[str, Json] = {"rebuild_index": REBUILD, "purge": {}, "repair_content_store": REPAIR}


@dataclass
class Both:
    """The world that both performers work on."""

    world: PurgeWorld

    @property
    def settings(self) -> Settings:
        return Settings.model_validate(self.world.fields)

    @contextlib.asynccontextmanager
    async def performing(self) -> AsyncIterator[None]:
        """The worker's and the runner's part, without their processes."""
        stop, crashes = asyncio.Event(), list[BaseException]()
        own = Own(self.settings)
        tasks = [
            asyncio.create_task(request_steps.run(self.settings, stop)),
            asyncio.create_task(
                operator_request_process.run(
                    own,
                    RUNNER,
                    stop,
                    carry_out=runner_steps.carrying_out(own),
                    stop_seconds=BOUND,
                    crashed=crashes.append,
                )
            ),
        ]
        try:
            yield
        finally:
            stop.set()
            await asyncio.wait_for(asyncio.gather(*tasks), 2 * BOUND)
            assert crashes == []


@pytest.fixture(autouse=True)
def often(monkeypatch: pytest.MonkeyPatch) -> None:
    """A part that rests looks again at once: nothing here waits half a minute."""
    monkeypatch.setattr(operator_request_loop, "EVERY_SECONDS", 0.05)


@pytest.fixture
async def world(bench: Bench, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    (tmp_path / "world").mkdir()
    async with purge_world(bench.url, tmp_path / "world") as made:
        yield made


async def asked(rig: Rig, name: str, **arguments: Any) -> int:
    found = await rig.ok(name, **arguments)
    return int(found["request"]["number"])


async def carried(rig: Rig, number: int) -> Json:
    """The request as ``get_request`` gives it once it is over."""
    async with asyncio.timeout(BOUND):
        while (await rig.stored(number))["state"] in ("queued", "running"):
            await asyncio.sleep(0.02)
    return await rig.get(number)


def shown(found: Json) -> Json | None:
    assert (found["state"], found["failed_code"]) == ("done", None), found
    (step,) = found["result"]["steps"]
    assert step["outcome"] == "done"
    report: Json | None = step["report"]
    return report


async def confirmed(rig: Rig, name: str, **arguments: Any) -> Json:
    number = await asked(rig, name, **arguments)
    seen = await rig.read(number)
    assert (seen["state"], seen["confirmable"]) == ("waiting", True), seen
    status, found = await rig.confirm(seen)
    assert (status, found["state"]) == (202, "queued"), found
    return await carried(rig, number)


async def stored(world: PurgeWorld) -> Json:
    """Every store but the queue of the requests."""
    found = await world.everything()
    del found["tables"]["operator_requests"]
    return found


# --- 1 and 6: each of the eight, and what is not said --------------------------------------------


async def test_each_of_the_eight_from_the_tool_to_its_result(
    bench: Bench, world: PurgeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    await due(world)
    both = Both(world)
    caplog.set_level(logging.DEBUG, logger="brain")
    source = str(world.source())
    async with requests(bench) as rig, both.performing():
        assert shown(await carried(rig, await asked(rig, "ensure_bucket"))) is None

        queued = shown(await carried(rig, await asked(rig, "reindex_source", source=source)))
        assert queued is not None
        jobs = await world.rows("SELECT kind, payload ->> 'source_id' FROM jobs WHERE id = %s",
                                UUID(queued["job_id"]))  # fmt: skip
        assert jobs == [("reindex", source)]

        looked = shown(await carried(rig, await asked(rig, "check_index")))
        assert looked is not None
        assert looked["state"] in ("ok", "pending", "count")

        dry = await content_check.execute(
            both.settings, dry_run=True, allow_missing=False, allow_unknown=False
        )
        checked = shown(await carried(rig, await asked(rig, "check_content_store")))
        assert checked == {"counts": dry.counts.shown(), "refused": []}

        planned = await purge.execute(both.settings, dry_run=True)
        assert all(planned.totals.values())
        counted = shown(await carried(rig, await asked(rig, "count_purge")))
        assert counted == {"window_seconds": WINDOW, "due": planned.totals}

        built = shown(await confirmed(rig, "rebuild_index", **REBUILD))
        assert built is not None
        assert (built["catch_up_failed"], built["documents"] > 0) == (0, True)

        purged = shown(await confirmed(rig, "purge"))
        assert purged is not None
        assert (purged["stopped"], purged["stopped_more"]) == ([], 0)
        assert {name: purged["totals"][name] for name in planned.totals} == planned.totals
        after = await purge.execute(both.settings, dry_run=True)
        assert not any(after.totals.values())

        dry = await content_check.execute(
            both.settings, dry_run=True, allow_missing=False, allow_unknown=False
        )
        repaired = shown(await confirmed(rig, "repair_content_store", **REPAIR))
        assert repaired == {"counts": dry.counts.shown(), "refused": []}

    said = [json.dumps(each.__dict__, default=str) for each in caplog.records
            if each.name.startswith("brain")]  # fmt: skip
    assert said, "nothing was captured"
    secrets = [p.read_text().strip() for p in Path(world.fields["secrets_dir"]).glob("*")]
    for canary in (CANARY, world.bucket, *(each for each in secrets if len(each) > 5)):
        assert not [each for each in said if canary in each]


# --- 2: without a confirmation nothing begins ----------------------------------------------------


@pytest.mark.parametrize("name", CONFIRMED)
async def test_without_a_confirmation_nothing_begins(
    bench: Bench, world: PurgeWorld, name: str
) -> None:
    await due(world)
    async with requests(bench) as rig, Both(world).performing():
        shown(await carried(rig, await asked(rig, "count_purge")))
        before = await stored(world)

        async def looked() -> None:
            """Both performers have looked at the queue once more: each ends a later request."""
            for direct in ("check_index", "count_purge"):
                shown(await carried(rig, await asked(rig, direct)))
            found = await stored(world)
            found["tables"].pop("jobs", None)
            assert found == {**before, "tables": {k: v for k, v in before["tables"].items()
                                                  if k != "jobs"}}  # fmt: skip

        waiting = await asked(rig, name, **CONFIRMED[name])
        await looked()
        assert (await rig.stored(waiting))["state"] == "waiting"
        status, found = await rig.reject(waiting)
        assert found["state"] == "rejected", (status, found)
        await looked()

        # Asked 24 hours and a second ago: the table lets nobody move the time of one that is
        # there, so this one is put there so.
        step = {"action": name, **CONFIRMED[name]}
        performer = WORKER if name == "rebuild_index" else RUNNER
        old = await put(bench.conn, "expired", performer=performer, steps=[step])
        seen = await rig.read(old)
        assert (seen["state"], seen["confirmable"]) == ("expired", False)
        status, found = await rig.confirm(seen)
        assert (status, found["code"]) == (409, "expired"), found
        await looked()
        assert (await rig.get(old))["state"] == "expired"


# --- 3: a removed source, one that is off, and a second ask --------------------------------------


async def test_a_source_that_cannot_be_indexed(bench: Bench, world: PurgeWorld) -> None:
    await world.settle()
    source, other = str(world.source()), str(world.source(other=True))
    await world.rows("UPDATE sources SET enabled = false WHERE id = %s", world.source())
    await world.remove_source(other=True)
    async with requests(bench) as rig, Both(world).performing():
        assert (await rig.refused("reindex_source", source=other))["code"] == "removed"
        found = await carried(rig, await asked(rig, "reindex_source", source=source))
        assert (found["state"], found["failed_code"]) == ("failed", "source_off")


@pytest.mark.parametrize("name", ["reindex_source", *DIRECT])
async def test_a_second_ask_while_the_first_is_not_finished(
    bench: Bench, world: PurgeWorld, name: str
) -> None:
    arguments = {"source": str(world.source())} if name == "reindex_source" else {}
    async with requests(bench) as rig:  # nothing carries it out
        number = await asked(rig, name, **arguments)
        error = await rig.refused(name, **arguments)
        assert (error["code"], error["number"]) == ("already_waiting", number)


async def test_a_reindex_while_the_job_of_an_earlier_one_has_not_ended(
    bench: Bench, world: PurgeWorld
) -> None:
    source = str(world.source())
    async with requests(bench) as rig, Both(world).performing():
        shown(await carried(rig, await asked(rig, "reindex_source", source=source)))
        found = await carried(rig, await asked(rig, "reindex_source", source=source))
        assert (found["state"], found["failed_code"]) == ("failed", "busy")


# --- 4: what a person may confirm ----------------------------------------------------------------


async def ended_row(
    rig: Rig, action: str, state: str, report: Json | None, ago: timedelta = timedelta()
) -> None:
    """A request of ``action`` that ended this long ago, with this report."""
    number = await put(
        rig.bench.conn, "running", needs_person=False, performer=RUNNER, steps=[{"action": action}]
    )
    step = {"action": action, "outcome": state, "code": None, "report": report}
    await update(
        rig.bench.conn,
        number,
        "state = %s, started_at = now() - %s::interval, finished_at = now() - %s::interval, "
        "failed_code = %s, result = %s",
        state,
        ago,
        ago,
        "incomplete" if state == "failed" else None,
        json.dumps({"steps": [step]}),
    )


def count(window: int = WINDOW, due: int = 1) -> Json:
    return {"window_seconds": window, "due": dict.fromkeys(("removed", "retired", "deleted"), due)}


DAY_AGO = timedelta(hours=24)


@pytest.mark.parametrize(
    ("last", "holds"),
    [
        (None, False),
        ((DAY_AGO - timedelta(minutes=1), count()), True),
        ((DAY_AGO + timedelta(seconds=1), count()), False),
        ((timedelta(), {"due": count()["due"]}), False),
    ],
    ids=["no count", "under 24 hours", "24 hours and a second", "no window"],
)
async def test_a_purge_is_confirmed_only_with_a_count(
    bench: Bench, last: tuple[timedelta, Json] | None, holds: bool
) -> None:
    async with requests(bench, purge_retention_seconds=CONSOLE_WINDOW) as rig:
        if last is not None:
            await ended_row(rig, "count_purge", "done", last[1], last[0])
        number = await asked(rig, "purge")
        # A count without its window is not of the contract, and the runner never ends one so.
        known = [] if last is None else contract.job_report_problems("count_purge", last[1])
        seen = (await rig.page("GET", f"{REQUESTS}/{number}", b"", *known)).json()["request"]
        assert (seen["confirmable"], seen["why_not"]) == (holds, None if holds else "not_counted")
        assert seen["proposed"]["window_seconds"] == CONSOLE_WINDOW
        if last is not None:
            assert seen["proposed"]["last_count"]["report"] == last[1]
        else:
            assert seen["proposed"]["last_count"] is None
        before = await rig.bench.everything()
        status, found = await rig.confirm(seen)
        if holds:
            assert (status, found["state"]) == (202, "queued"), found
        else:
            assert (status, found["code"], found["message"]) == (409, "not_counted", NOT_COUNTED)
            assert await rig.bench.everything() == before


async def test_the_last_that_is_done_is_what_is_shown(bench: Bench) -> None:
    """A count and a check that failed afterwards say nothing."""
    async with requests(bench) as rig:
        await ended_row(rig, "count_purge", "done", count(due=3), timedelta(hours=2))
        await ended_row(rig, "count_purge", "failed", count(due=9), timedelta(hours=1))
        seen = await rig.read(await asked(rig, "purge"))
        assert seen["proposed"]["window_seconds"] is None
        assert seen["proposed"]["last_count"]["report"] == count(due=3)

        number = await asked(rig, "repair_content_store", **REPAIR)
        seen = await rig.read(number)
        assert seen["proposed"] == {"last_check": None}
        assert seen["confirmable"]  # without a check: its own limits hold
        await rig.reject(number)
        full = dict.fromkeys(("objects", "rows", "adopted", "lost_results", "lost_sources",
                              "lost_unused", "foreign"), 0)  # fmt: skip
        counts = {"counts": full, "refused": []}
        await ended_row(rig, "check_content_store", "done", counts, timedelta(days=3))
        await ended_row(rig, "check_content_store", "failed", None, timedelta(days=1))
        seen = await rig.read(await asked(rig, "repair_content_store", **REPAIR))
        assert seen["proposed"]["last_check"]["report"] == counts


# --- 5: no runner --------------------------------------------------------------------------------


async def test_what_no_runner_takes_is_expired_after_24_hours(bench: Bench) -> None:
    await with_a_clock(bench)
    async with requests(bench) as rig:
        number = await asked(rig, "count_purge")
        assert (await rig.get(number))["state"] == "queued"
        await aged(bench)
        assert (await rig.get(number))["state"] == "expired"
