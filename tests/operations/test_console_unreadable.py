"""A source row whose settings Python cannot represent, which only SQL can write
(``docs/work/M13-7.md`` decision 12, criterion 11). Real PostgreSQL and a real directory. Synthetic
data only."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core.log import JsonFormatter
from brain.core.principals import Subject, parse_principal
from brain.core.source_secret_names_policy import source_secret_name
from brain.permissions import evaluator
from tests.operations.console_write_support import ENTERED, NOW, VALUE, Bench, seen, stated
from tests.operations.support import UNAVAILABLE_BODY, run
from tests.operations.test_console_sync_remove import fill, work_one
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio

INTEGER = "7" * 5000  # raises in every read of the row
FRACTION = "7" * 400 + ".5"  # becomes infinity: raises where a digest is computed
FORMS = {
    "integer": f'{{"n": {INTEGER}}}',
    "nested integer": f'{{"a": [{{"n": {INTEGER}}}]}}',
    "fraction": f'{{"n": {FRACTION}}}',
    "nested fraction": f'{{"a": [{{"n": {FRACTION}}}]}}',
    # The settings themselves are not counted, and 32 levels may be written (M13-18).
    "33 deep": '{"n": ' + "[" * 32 + "1" + "]" * 32 + "}",
}
FORM = pytest.mark.parametrize("form", FORMS.values(), ids=FORMS)
WARNING = "source settings not readable"


async def spoil(bench: Bench, source: dict[str, Any], form: str) -> None:
    """Write the number into the settings of ``source``, beside what they hold."""
    await bench.rows(
        "UPDATE sources SET config = config || %s::jsonb WHERE id = %s", form, source["id"]
    )


async def row_of(bench: Bench, source: dict[str, Any]) -> str:
    ((text,),) = await bench.rows("SELECT s::text FROM sources s WHERE id = %s", source["id"])
    return str(text)


async def state_of(bench: Bench, source: dict[str, Any]) -> tuple[Any, ...]:
    """Enabled, removed and bound, from the database."""
    (found,) = await bench.rows(
        "SELECT enabled, removed_at IS NOT NULL, EXISTS (SELECT 1 FROM source_secret_bindings b "
        "WHERE b.source_id = s.id) FROM sources s WHERE id = %s",
        source["id"],
    )
    return found


def own_files(bench: Bench, source: dict[str, Any]) -> list[Path]:
    prefix = source_secret_name(UUID(source["id"]), "x").removesuffix("x")
    return [path for path in bench.entered.iterdir() if path.name.startswith(prefix)]


def warned(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The ids of the warnings so far; forgets every record."""
    found = [r.__dict__["fields"]["source_id"] for r in caplog.records if r.message == WARNING]
    caplog.clear()
    return found


@FORM
@pytest.mark.parametrize("state", ["on", "off", "removed"])
async def test_the_others_are_listed_and_written_as_always(
    bench: Bench, form: str, state: str, caplog: pytest.LogCaptureFixture
) -> None:
    bad = await bench.ready("bad", ENTERED, on=True)
    await run(bench.conn, UUID(bad["id"]), "backfill", "succeeded", NOW)
    if state == "off":
        await bench.post(bad, "disable")
    elif state == "removed":
        await bench.ok("DELETE", f"/{bad['id']}")
    plain = await bench.add("plain", {})
    await spoil(bench, plain, form)  # it names no secret: nobody can say so
    await spoil(bench, bad, form)
    before = [await row_of(bench, each) for each in (bad, plain)]
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    # A removed source's settings are not read for the list, so it is not known to be a bad one.
    ids = sorted(each["id"] for each in (bad, plain) if (each, state) != (bad, "removed"))
    text = ""

    def warnings(expected: list[str]) -> None:
        nonlocal text
        text += "".join(JsonFormatter().format(record) for record in caplog.records)
        assert sorted(warned(caplog)) == expected

    other = await bench.add("other", ENTERED)
    warnings([])
    listed = {each["name"]: each for each in (await bench.ok("GET", ""))["sources"]}
    warnings(ids)
    assert set(listed) == {"bad", "plain", "other"}
    for name in ("bad", "plain"):
        found = listed[name]["credential_state"], listed[name]["settings_digest"]
        assert found == ("outdated", None)
    assert listed["bad"]["state"] == state
    assert listed["bad"]["last_sync"]["status"] == "succeeded"
    assert listed["other"]["credential_state"] == "missing"

    # Another source goes through every write, and no answer has read the bad ones' settings.
    other = await bench.store(other)
    warnings([])
    other = await bench.approve(other)
    warnings([])
    other = await bench.edited(other, {**ENTERED, "a": 1})
    warnings([])
    other = await bench.approve(other)
    warnings([])
    await bench.post(other, "enable")
    warnings([])
    await bench.post(other, "sync")
    await bench.post(other, "test")
    caplog.clear()
    await bench.post(other, "disable")
    warnings([])
    await bench.ok("DELETE", f"/{other['id']}")
    warnings([])

    # The bad one's own detail is the fixed 503, with one warning.
    response = await bench.send("GET", f"/{bad['id']}")
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    text += "".join(JsonFormatter().format(record) for record in caplog.records)
    assert warned(caplog) == [bad["id"]]
    assert "7" * 20 not in text  # the stored number; a shorter run is in a time of the log too
    assert [await row_of(bench, each) for each in (bad, plain)] == before


async def visible(bench: Bench, source: dict[str, Any]) -> int:
    rows = await bench.rows("SELECT id FROM assets")
    reader = Subject("user", "reader", [parse_principal(f"{bench.type}:group/readers")])
    found = await evaluator.visible(
        bench.conn,
        reader,
        scope(UUID(source["id"]), principals=reader),
        [each[0] for each in rows],
        freshness=evaluator.freshness_from_settings(bench.settings),
        clock=lambda: NOW,
    )
    return len(found)


@FORM
async def test_the_emergency_stop_works_on_the_bad_one(bench: Bench, form: str) -> None:
    fill(bench)
    source = await bench.ready("wiki", ENTERED, on=True)
    await bench.post(source, "sync")
    await work_one(bench)
    await spoil(bench, source, form)
    path = f"/{source['id']}"
    assert await visible(bench, source) == 1
    assert (own_files(bench, source)[0]).read_text() == VALUE

    response = await bench.send("POST", f"{path}/disable", {})
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert await state_of(bench, source) == (False, False, True)
    assert await visible(bench, source) == 0
    (listed,) = (await bench.ok("GET", ""))["sources"]
    assert listed["state"] == "off"
    after = await row_of(bench, source)
    await bench.send("POST", f"{path}/disable", {})  # repeating it writes nothing
    assert await row_of(bench, source) == after

    await bench.rows("UPDATE sources SET enabled = true WHERE id = %s", source["id"])
    response = await bench.send("DELETE", path)
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert await state_of(bench, source) == (False, True, False)
    assert own_files(bench, source) == []
    assert await visible(bench, source) == 0
    after = await row_of(bench, source)
    assert (await bench.send("DELETE", path)).status_code == 503
    assert await row_of(bench, source) == after
    assert await bench.refused("POST", f"{path}/disable", {}) == (409, "removed", None)


@FORM
async def test_every_other_write_leaves_the_bad_one_as_it_was(bench: Bench, form: str) -> None:
    source = await bench.ready("wiki", ENTERED, on=True)
    await spoil(bench, source, form)
    before = await bench.everything()
    path = f"/{source['id']}"
    pinned = stated(source)
    answers = [
        await bench.send("PUT", path, bench.edit(source, {})),
        await bench.send("PUT", f"{path}/credentials/token", {**pinned, "value": "other"}),
        await bench.send("POST", f"{path}/approve", {**pinned, "references": ["console:token"]}),
        await bench.send("POST", f"{path}/enable", pinned),
        await bench.send("POST", f"{path}/test", seen(source)),
    ]
    assert [each.status_code for each in answers] == [503] * 5
    assert await bench.everything() == before
    assert own_files(bench, source)[0].read_text() == VALUE
    # `sync` needs no digest: it queues for the form that can be read.
    response = await bench.send("POST", f"{path}/sync", {})
    assert response.status_code == (503 if INTEGER in form else 202)
    assert await row_of(bench, source) == before["sources"][0]


async def test_an_unknown_source_is_still_unknown(bench: Bench) -> None:
    unknown = "/00000000-0000-4000-8000-000000000000"
    assert await bench.refused("DELETE", unknown) == (404, "not_found", None)
    assert await bench.refused("POST", f"{unknown}/disable", {}) == (404, "not_found", None)
    gone = await bench.add("wiki", {})
    await bench.ok("DELETE", f"/{gone['id']}")
    path = f"/{gone['id']}/disable"
    assert await bench.refused("POST", path, {}) == (409, "removed", None)
