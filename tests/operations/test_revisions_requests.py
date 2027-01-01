"""The two actions on earlier revisions as requests (M12-111 criterion 7): what lets a person
confirm, on the console's routes, and what the request runner does, on real stores. Synthetic
data only."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from tests.core.operator_request_support import PERSON, put
from tests.operations.console_write_support import ENTERED
from tests.operations.purge_support import PurgeWorld, purge_world
from tests.operations.request_tool_support import Bench, Json, Rig, requests
from tests.operations.revisions_support import BETA, ITEM, OLD, history, sha
from tests.operations.runner_support import Site, report

pytestmark = pytest.mark.anyio

DIGEST = "a" * 64


async def counted(rig: Rig, source: str, digest: str, ids: list[str], age: str = "0 hours") -> None:
    """A count that is done, as the runner writes it."""
    step = {"action": "count_revisions", "source": source, "item": "page-1"}
    number = await put(rig.bench.conn, "running", steps=[step])
    listed = [
        {"id": each, "source_revision": "r1", "fetched_at": "2026-01-01T00:00:00.000000Z",
         "size": 4, "shared": 0, "state": "fetched"}
        for each in ids
    ]  # fmt: skip
    found = {"source": source, "item": "page-1", "revisions": listed, "more": 0, "digest": digest}
    result = {
        "steps": [{"action": step["action"], "outcome": "done", "code": None, "report": found}]
    }
    ends = "state = 'done', result = %s, finished_at = now() - %s::interval"
    await rig.update(number, ends, json.dumps(result), age)


async def removal_asked(rig: Rig, source: str, ids: list[str] | None) -> int:
    told = await rig.both.ok(
        "remove_revisions", source=source, item="page-1", revisions=ids, expected_digest=DIGEST
    )
    found: Json = told["request"]
    assert (found["state"], found["needs_person"]) == ("waiting", True)
    return int(found["number"])


@pytest.mark.parametrize(
    ("count", "confirmable"),
    [
        (None, False),
        ({"digest": DIGEST, "age": "25 hours"}, False),
        ({"digest": "b" * 64}, False),
        ({"digest": DIGEST, "shown": []}, False),
        ({"digest": DIGEST}, True),
    ],
    ids=["no count", "an old one", "another list", "a revision not shown", "one that fits"],
)
async def test_what_lets_a_person_confirm(
    bench: Bench, count: dict[str, Any] | None, confirmable: bool
) -> None:
    async with requests(bench, performs=False) as rig:
        source = (await bench.ready("wiki", ENTERED))["id"]
        revision = str(uuid4())
        if count is not None:
            shown = count.get("shown", [revision])
            await counted(rig, source, count["digest"], shown, count.get("age", "0 hours"))
        number = await removal_asked(rig, source, [revision])
        seen = await rig.read(number)
        assert (seen["confirmable"], seen["why_not"]) == (
            (True, None) if confirmable else (False, "not_counted")
        )
        assert seen["proposed"]["source_name"] == "wiki"
        assert seen["proposed"]["revisions"]["revisions"] == [revision]
        status, _ = await rig.confirm(seen)
        assert status == (202 if confirmable else 409)
        assert (await rig.stored(number))["state"] == ("queued" if confirmable else "waiting")


# --- the runner ----------------------------------------------------------------------------------


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


async def site_of(world: PurgeWorld, tmp: Path) -> Site:
    directory = tmp / "runner"
    directory.mkdir()
    site = Site(world.url, world.url, directory, world.fields)
    await site.identities()
    return site


async def test_the_runner_counts_and_removes(world: PurgeWorld, tmp_path: Path) -> None:
    made = await history(world)
    site = await site_of(world, tmp_path)
    of = {"source": str(world.source()), "item": ITEM}
    count = {"action": "count_revisions", **of}
    (found,) = await site.carried(await site.ask(count, needs_person=False))
    assert found.state == "done", found.result
    listed = report(found)[2]
    assert {each["id"] for each in listed["revisions"]} == {str(each) for each in made.earlier}
    assert OLD not in json.dumps(found.result)

    remove = {
        "action": "remove_revisions",
        **of,
        "revisions": [str(made.ids["beta"]), str(made.ids["retag"])],
        "expected_digest": listed["digest"],
    }
    # Queued while no runner runs: nothing happens.
    unconfirmed = await site.ask(remove, needs_person=False)
    assert (await site.get(unconfirmed)).state == "queued"
    assert await made.held(BETA)
    (refused,) = await site.carried(unconfirmed)
    assert refused.failed_code == "not_confirmed"
    assert await made.held(BETA)

    confirmed = await site.ask(remove)
    await site.disable(PERSON)
    (refused,) = await site.carried(confirmed)
    assert refused.failed_code == "not_allowed"
    assert await made.held(BETA)
    await site.identities()
    await world.rows("UPDATE service_identities SET enabled = true")

    older = {**remove, "expected_digest": DIGEST}
    current = {**remove, "revisions": [str(made.ids["gamma"])]}
    for step, code in ((older, "list_changed"), (current, "current_revision")):
        (refused,) = await site.carried(await site.ask(step))
        assert refused.failed_code == code, refused.result
        assert await made.held(BETA)

    with pytest.MonkeyPatch.context() as patch:  # a lock that is not given after step 1
        patch.setenv("PGOPTIONS", "-c lock_timeout=500")
        async with await psycopg.AsyncConnection.connect(world.url) as holder:
            await holder.execute(
                "SELECT 1 FROM content_objects WHERE content_hash = %s FOR UPDATE", (sha(BETA),)
            )
            (left,) = await site.carried(await site.ask(remove))
    assert left.failed_code == "incomplete", left.result
    assert set(report(left)[2]["unfinished"]) == set(remove["revisions"])

    (done,) = await site.carried(await site.ask(remove))
    assert done.state == "done", done.result
    told = report(done)[2]
    assert set(told["removed"]) == set(remove["revisions"])
    assert (told["unfinished"], told["held_elsewhere"]) == ([], 0)
    assert OLD not in json.dumps(done.result)
    assert not await made.held(BETA)
    await made.accounted()
