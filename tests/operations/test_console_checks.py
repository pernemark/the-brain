"""``POST /api/sources/check`` (``docs/work/M13-28.md`` decision 4, criterion 1): what adding would
refuse, what a person would have to look at, and nothing stored. Real PostgreSQL and a real
directory. Synthetic data only."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest

from brain.operations import onboard_source
from tests.operations.console_support import add, approve, own
from tests.operations.console_write_support import ENTERED, NOW, UNKNOWN, Bench
from tests.operations.unconfirmed_support import insert, marked, second_session, until_a_lock

pytestmark = pytest.mark.anyio

AUDIT = ("source added", "source updated", "source write", "console write", "bound")


async def check(bench: Bench, name: str, config: object, **keys: Any) -> dict[str, Any]:
    """The answer to a check that changed no row and no file."""
    before = await bench.everything(), bench.files()
    found = await bench.ok("POST", "/check", bench.definition(name, config, **keys))
    assert (await bench.everything(), bench.files()) == before
    return found


async def test_a_new_name_is_looked_at_and_not_stored(
    bench: Bench, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    config = {**ENTERED, "x": {"other_ref": "placed"}}
    found = await check(bench, "wiki", config, schedule="0 * * * *")
    assert found["exists"] is False
    assert found["references"] == ["console:token", "placed"]
    credentials = found["review"]["credentials"]
    assert [(each["name"], each["use"]) for each in credentials] == [
        ("console:token", "own"),
        ("placed", "first"),
    ]
    assert found["review"]["access"] == [{"code": "unknown_type", "where": None}]
    messages = [record.getMessage() for record in caplog.records]
    assert not [text for text in messages if any(word in text for word in AUDIT)]
    # The control: the same request to the other route stores it, and says so.
    caplog.clear()
    await bench.ok("POST", "", bench.definition("wiki", config))
    messages = [record.getMessage() for record in caplog.records]
    assert [text for text in messages if any(word in text for word in AUDIT)]


async def test_the_look_is_the_one_of_the_stored_source(bench: Bench) -> None:
    console = bench.rebuilt()
    config = {"base_url": "https://wiki.example.org", "token_ref": "placed"}
    other = await add(bench.conn, "other", connector_type=bench.type, config=config)
    await approve(bench.conn, other, "placed")
    found = await check(console, "wiki", config)
    stored = await console.add("wiki", config)
    assert found["review"] == stored["review"]
    assert [each["id"] for each in found["review"]["credentials"][0]["used_by"]] == [str(other)]


async def test_a_live_name_of_the_type_is_checked_as_a_change(bench: Bench) -> None:
    source = await bench.ready(config={**ENTERED, "a": 1}, on=True)
    same = await check(bench, "wiki", {**ENTERED, "a": 1})
    assert same["exists"] is True
    assert ["no reconcile schedule" in text for text in same["warnings"]] == [True]
    assert same["review"]["credentials"][0]["use"] == "own"
    other = await check(bench, "wiki", {"token_ref": "placed"})
    assert (other["exists"], other["references"]) == (True, ["placed"])
    assert await bench.detail(source) == source


async def test_the_sources_own_approval_is_compared_with_the_checked_settings(
    bench: Bench,
) -> None:
    config = {"token_ref": "placed", "url": "https://a.invalid"}
    source_id = await add(bench.conn, "wiki", connector_type=bench.type, config=config)
    await approve(bench.conn, source_id, "placed")
    for settings, use in (
        (config, "approved"),
        ({**config, "url": "https://b.invalid"}, "changed"),
    ):
        found = await check(bench, "wiki", settings)
        assert found["review"]["credentials"][0]["use"] == use


async def test_a_check_leaves_the_mark(bench: Bench) -> None:
    source_id = await insert(bench.conn, "wiki", bench.type, {"a": 1})
    await check(bench, "wiki", {"a": 2})
    assert await marked(bench.conn, source_id)


async def test_a_check_waits_for_no_later_writer(bench: Bench) -> None:
    """It takes the row lock as an edit does, and is let go with the answer."""
    source_id = await insert(bench.conn, "wiki", bench.type, {"a": 1})
    async with second_session(bench.url) as other:
        async with other.transaction():
            await onboard_source.locked(other, source_id)
            waiting = asyncio.create_task(check(bench, "wiki", {"a": 2}))
            await until_a_lock(bench.conn)
        assert (await waiting)["exists"] is True


BAD: list[tuple[dict[str, Any], int, str, str | None]] = [
    ({"name": ""}, 422, "invalid", "name"),
    ({"connector_type": "unknown"}, 422, "invalid", "connector_type"),
    ({"schedule": "x"}, 422, "invalid", "schedule"),
    ({"reconcile_schedule": "x"}, 422, "invalid", "reconcile_schedule"),
    ({"schedule": None, "reconcile_schedule": "0 2 * * *"}, 200, "", None),
    ({"settings": {"password": "x"}}, 422, "invalid", "settings"),
    ({"settings": {"token_ref": "not a name"}}, 422, "invalid", "settings"),
    ({"settings": {"token_ref": "console:A"}}, 422, "invalid", "settings"),
    ({"settings": {"token_ref": own(UUID(UNKNOWN))}}, 422, "invalid", "settings"),
    ({"settings": []}, 422, "invalid", "settings"),
    ({"settings": {"a": "x" * 70_000}}, 422, "invalid", "settings"),
    ({"extra": 1}, 422, "invalid", None),
]


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize(
    ("changed", "status", "code", "field"), BAD, ids=lambda value: str(value)[:40]
)
async def test_it_refuses_exactly_what_adding_refuses(
    bench: Bench,
    changed: dict[str, Any],
    status: int,
    code: str,
    field: str | None,
    live: bool,
) -> None:
    """For a new name the two answers are the same; for a live one it is the refusal of the
    settings, not of the name."""
    if live:
        await insert(bench.conn, "wiki", bench.type, {})
    body = {**bench.definition("wiki"), **changed}
    if status == 200:
        assert (await bench.send("POST", "/check", body)).status_code == 200
        if not live:
            assert (await bench.send("POST", "", body)).status_code == 201
        return
    refused = await bench.refused("POST", "/check", body)
    assert refused == (status, code, field)
    if not live:
        before = await bench.send("POST", "/check", body)
        added = await bench.send("POST", "", body)
        assert before.json() == added.json()


@pytest.mark.parametrize("case", ["removed", "other type"])
async def test_a_name_that_is_taken_for_adding_is_taken(bench: Bench, case: str) -> None:
    if case == "removed":
        await add(bench.conn, "wiki", connector_type=bench.type, removed_at=NOW)
    else:
        await add(bench.conn, "wiki", connector_type="another")
    body = bench.definition("wiki")
    assert await bench.refused("POST", "/check", body) == (409, "name_taken", "name")
    assert await bench.refused("POST", "", body) == (409, "name_taken", "name")


async def test_without_a_directory_a_name_of_the_console_is_refused_as_adding_does(
    bench: Bench,
) -> None:
    console = bench.rebuilt(source_secrets_dir=None)
    body = console.definition("wiki", ENTERED)
    answers = [await console.send("POST", path, body) for path in ("/check", "")]
    assert (answers[0].status_code == 200) == (answers[1].status_code == 201)
    assert answers[0].status_code == 200 or answers[0].json() == answers[1].json()


async def test_it_is_only_for_an_operator_and_only_a_post(bench: Bench) -> None:
    body = bench.definition("wiki")
    person = bench.console.token(name="somebody")
    assert (await bench.send("POST", "/check", body, token=person)).status_code == 403
    for method in ("PUT", "DELETE", "GET"):
        found = await bench.send(method, "/check", body if method == "PUT" else None)
        assert found.status_code in (404, 405)
