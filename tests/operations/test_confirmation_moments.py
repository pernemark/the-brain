"""At every moment of a confirmation (``docs/work/M13-24.md`` decision 6 and criterion 5): the
cells of the table that no other test holds. The columns are an edit of the address, an edit there
and back, and ``disable_source``. Barriers and row locks, not times. Real PostgreSQL and a real
directory for credentials. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from tests.operations.console_write_support import VALUE, shown
from tests.operations.request_tool_support import Bench, Json, Rig, requests
from tests.operations.setup_support import (
    DONE,
    A,
    B,
    before,
    confirmed,
    failed,
    set_up,
    state_of,
    stored,
)
from tests.operations.test_request_confirm import draft, says
from tests.operations.test_setup_off import ending, switch
from tests.operations.unconfirmed_support import until_a_lock

pytestmark = pytest.mark.anyio

CHANGED = (409, "changed")
GOES = (202, "queued")
ADDRESS, BACK, OFF = "address", "there and back", "disable_source"


async def by_a_client(rig: Rig, source: Json, config: Json) -> None:
    """The client changes a draft; at once, while nothing of it needs a person."""
    body = rig.bench.edit_by_a_client(await rig.bench.detail(source), config)
    found = await rig.both.ok("edit_source", source=source["id"], **body)
    assert "request" not in found, found


async def change(rig: Rig, source: Json, column: str) -> None:
    """The address by the client while the source is a draft; switching off by either door."""
    if column == OFF:
        await switch(rig, "disable route", source)
        return
    await by_a_client(rig, source, B)
    if column == BACK:
        await by_a_client(rig, source, A)


async def typed_on(bench: Bench, seen: Json) -> int:
    """The status of what a page stores that shows ``seen``; a refusal stored nothing."""
    path = f"/{seen['id']}/credentials/token"
    body = {**shown(seen), "value": VALUE}
    before_, files = await bench.everything(), bench.files()
    answer = await bench.send("PUT", path, body)
    if answer.status_code != 200:
        assert (await bench.everything(), bench.files()) == (before_, files)
        assert answer.json()["error"]["code"] == "changed", answer.text
    return answer.status_code


def reached(rig: Rig) -> list[str]:
    """The address of each connection that was made."""
    return [str(each.config["base_url"]) for each in rig.bench.connector.sources]


# --- after asking, before the page is opened ------------------------------------------------------


async def test_there_and_back_before_the_page_is_opened(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        await change(rig, source, BACK)
        await stored(bench, source)
        seen = await rig.read(number)
        assert seen["source_detail"]["settings"] == A
        assert await says(rig, seen) == GOES
        assert await rig.outcome(number) == ("done", None, [DONE] * 4)
    assert reached(rig) == [A["base_url"]]


@pytest.mark.parametrize("on", [True, False], ids=["on", "draft"])
async def test_switched_off_before_the_page_is_opened(bench: Bench, on: bool) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", A, on=True) if on else await draft(rig, config=A)
        number = await set_up(rig, source)
        was = (await rig.read(number))["source_detail"]
        await change(rig, source, OFF)
        seen = await rig.read(number)
        assert (await state_of(bench, source))[0] is False
        if not on:
            assert seen["source_detail"] == was  # nothing changed
        await stored(bench, source)
        assert await says(rig, await rig.read(number)) == GOES
        assert await rig.outcome(number) == ("done", None, [DONE] * 4)
        assert (await state_of(bench, source))[0] is True  # the person confirmed ``enable``


# --- after the page has shown it, before the credential is stored ---------------------------------


@pytest.mark.parametrize(
    ("column", "on"), [(ADDRESS, False), (BACK, False), (OFF, True), (OFF, False)]
)
async def test_a_change_after_the_page_has_shown_it(bench: Bench, column: str, on: bool) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", A, on=True) if on else await draft(rig, config=A)
        number = await set_up(rig, source)
        seen, page = await rig.read(number), await bench.detail(source)
        await change(rig, source, column)
        if column == OFF and not on:
            assert await typed_on(bench, page) == 200
            assert await says(rig, await rig.read(number)) == GOES
            assert (await rig.outcome(number))[0] == "done"
        else:
            assert await typed_on(bench, page) == 409
            assert await says(rig, seen) == CHANGED
            assert (await rig.get(number))["state"] == "waiting"
            assert bench.connector.sources == []


# --- after the credential is stored, before the click ---------------------------------------------


async def test_an_address_after_the_credential_is_stored(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        await stored(bench, source)
        seen = await rig.read(number)
        body = bench.edit_by_a_client(await bench.detail(source), B)
        told = await rig.both.call("edit_source", source=source["id"], **body)
        error = json.loads(told.text)["error"]
        assert (error["code"], error["number"]) == ("already_waiting", number)
        await bench.edited(await bench.detail(source), B)  # a person, on another page
        assert await says(rig, seen) == CHANGED
    assert bench.connector.sources == []


# --- while ``confirm`` waits for the lock of the source, and the change was first -----------------

# Each as one transaction of another session, which holds the row when the click comes.
FIRST = {
    ADDRESS: ["config = config || jsonb_build_object('base_url', %(b)s::text)"],
    BACK: [
        "config = config || jsonb_build_object('base_url', %(b)s::text)",
        "config = config || jsonb_build_object('base_url', %(a)s::text)",
    ],
    OFF: ["enabled = false"],
}


@pytest.mark.parametrize("column", FIRST)
async def test_a_change_that_holds_the_source_when_the_click_comes(
    bench: Bench, column: str
) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", A, on=True)
        number = await set_up(rig, source)
        await stored(bench, source)
        seen = await rig.read(number)
        values = {"a": A["base_url"], "b": B["base_url"], "id": source["id"]}
        other = await bench.connection()
        async with other:
            async with other.transaction():
                for assignment in FIRST[column]:
                    await other.execute(
                        f"UPDATE sources SET {assignment}, "
                        "updated_at = updated_at + interval '1 second' WHERE id = %(id)s",
                        values,
                    )
                click = asyncio.create_task(says(rig, seen))
                await until_a_lock(bench.conn)
            assert await click == CHANGED
        assert (await rig.get(number))["state"] == "waiting"
    assert bench.connector.sources == []


# --- after the confirmation, before a step --------------------------------------------------------


async def test_there_and_back_before_the_test(bench: Bench) -> None:
    """The test compares the digest alone and goes on; ``enable`` after it does not."""
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        async def there_and_back() -> None:
            await bench.edited(await bench.detail(source), B)
            await bench.edited(await bench.detail(source), A)

        before(rig, "test", there_and_back)
        number = await confirmed(rig, source)
        found = await rig.outcome(number)
    steps = [DONE, DONE, DONE, failed("changed_since")]
    assert found == ("failed", "changed_since", steps)
    assert reached(rig) == [A["base_url"]]
    assert (await state_of(bench, source))[0] is False


STEPS = ("credentials", "approve", "test", "enable")
JOBS = "SELECT id, kind FROM jobs WHERE payload->>'source_id' = %s ORDER BY id"
APPROVALS = "SELECT config_digest, secret_names FROM source_secret_bindings WHERE source_id = %s"


async def since(bench: Bench, source: Json) -> tuple[list[Any], list[Any], int]:
    """What a step after the switch could have made: a job, an approval, a connection."""
    return (
        await bench.rows(JOBS, source["id"]),
        await bench.rows(APPROVALS, source["id"]),
        len(bench.connector.sources),
    )


@pytest.mark.parametrize("was", ["on", "off", "draft"])
@pytest.mark.parametrize("at", ["queued", *STEPS])
async def test_switched_off_after_the_confirmation(bench: Bench, at: str, was: str) -> None:
    async with requests(bench, performs=at != "queued") as rig:
        if was == "draft":
            source = await draft(rig, config=A)
        else:
            source = await bench.ready("wiki", A, on=was == "on")
        then: list[tuple[list[Any], list[Any], int]] = []

        async def off() -> None:
            await switch(rig, "disable route", source)
            then.append(await since(bench, source))

        if at != "queued":
            before(rig, at, off)
        number = await confirmed(rig, source)
        if at == "queued":
            await off()
        else:
            await ending(rig, number)
            await rig.idle()  # who was at work has written its end
    async with requests(bench) as rig:
        await rig.idle()  # a performer that starts now takes nothing of it
        found = await rig.get(number)
    if at == "queued":
        wanted: tuple[str, str | None] = ("lost", None)
    elif was == "on" and at != "test":
        wanted = ("failed", "changed_since")
    else:
        wanted = ("failed", "stopped")
    assert (found["state"], found["failed_code"]) == wanted
    steps = (
        [] if found["result"] is None else [each["outcome"] for each in found["result"]["steps"]]
    )
    if at == "queued":
        assert set(steps) <= {"not_started"}
    else:
        index = STEPS.index(at)
        assert steps[:index] == ["done"] * index
        assert steps[index] in ("failed", "not_started")
        assert steps[index + 1 :] == ["not_started"] * (len(STEPS) - index - 1)
    assert (await state_of(bench, source))[0] is False
    assert [await since(bench, source)] == then


# --- during the test ------------------------------------------------------------------------------


@pytest.mark.parametrize("column", [ADDRESS, BACK, OFF])
async def test_a_change_during_the_test(bench: Bench, column: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        held, release = asyncio.Event(), asyncio.Event()

        async def during(_: Any) -> None:
            held.set()
            await release.wait()

        bench.connector.hook = during
        number = await confirmed(rig, source)
        async with asyncio.timeout(30):
            await held.wait()
        if column == OFF:
            await switch(rig, "disable route", source)
        else:
            await bench.edited(await bench.detail(source), B)
            if column == BACK:
                await bench.edited(await bench.detail(source), A)
        release.set()
        await ending(rig, number)
        await rig.idle()  # who was at work has written its end
        state, steps = await ending(rig, number)
        code = (await rig.get(number))["failed_code"]
    wanted = {ADDRESS: "changed", BACK: "changed_since", OFF: "stopped"}[column]
    assert (state, code) == ("failed", wanted), steps
    if column != OFF:  # the test ended, with the address that was confirmed
        assert steps == [DONE, DONE, DONE, failed(wanted)]
    assert reached(rig) == [A["base_url"]]
    assert (await state_of(bench, source))[0] is False


# --- after the last step --------------------------------------------------------------------------


@pytest.mark.parametrize("column", [ADDRESS, BACK, OFF])
async def test_a_change_after_the_last_step(bench: Bench, column: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await confirmed(rig, source)
        assert await rig.outcome(number) == ("done", None, [DONE] * 4)
        if column == OFF:
            await switch(rig, "disable tool", source)
            await rig.idle()
            assert (await state_of(bench, source))[0] is False
        else:
            body = bench.edit_by_a_client(await bench.detail(source), B)
            found = await rig.both.ok("edit_source", source=source["id"], **body)
            asked = found["request"]
            assert (asked["state"], asked["needs_person"]) == ("waiting", True)
            assert asked["number"] != number
            if column == BACK:  # there by a person, and back: the request that was done stays so
                await bench.edited(await bench.detail(source), B)
                await bench.edited(await bench.detail(source), A)
        assert (await rig.get(number))["state"] == "done"
    assert reached(rig) == [A["base_url"]]


# --- beside a person's confirmation of another request (criterion 5) ------------------------------

SETS = {
    "set_identity_sources": {"sources": ["other"]},
    "set_identity_principals": {"principals": ["fake:group/new"]},
}


@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
async def test_beside_a_confirmation_of_another_request(bench: Bench, enabled: bool) -> None:
    """What a person confirmed and the platform is carrying out opens nothing to the client."""
    async with requests(bench) as rig:
        other = await bench.ready("other", A, on=False)
        unconfirmed = await draft(rig, "second", A)
        await bench.conn.execute(
            "INSERT INTO service_identities (name, enabled) VALUES ('reader', %s)", (enabled,)
        )
        source = await draft(rig, config=A)
        held, release = asyncio.Event(), asyncio.Event()

        async def hold_here() -> None:
            held.set()
            await release.wait()

        before(rig, "approve", hold_here)
        number = await confirmed(rig, source)
        async with asyncio.timeout(30):
            await held.wait()
        read = await rig.both.ok("get_service_identity", name="reader")
        digest = read["identity"]["digest"]
        config = await bench.detail(other)
        calls: dict[str, dict[str, Any]] = {
            "edit_source": {
                "source": other["id"],
                **bench.edit_by_a_client(config, B),
            },
            "test_source": rig.about(unconfirmed),
            **{
                tool: {"name": "reader", "expected_digest": digest, **arguments}
                for tool, arguments in SETS.items()
            },
        }
        was = await bench.rows("SELECT config::text, enabled FROM sources ORDER BY name")
        for tool, arguments in calls.items():
            found = await rig.both.ok(tool, **arguments)
            asked = found["request"]
            assert (asked["state"], asked["needs_person"]) == ("waiting", True), tool
        assert await bench.rows("SELECT config::text, enabled FROM sources ORDER BY name") == was
        assert (
            await bench.rows(
                "SELECT 1 FROM service_identity_sources UNION ALL "
                "SELECT 1 FROM service_identity_principals"
            )
            == []
        )
        release.set()
        assert await rig.outcome(number) == ("done", None, [DONE] * 4)
