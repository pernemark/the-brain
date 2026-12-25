"""The mark of settings that nobody has confirmed, for the operator's commands
(``docs/work/M13-28.md`` decision 2, criteria 2 and 3): ``bind``, ``dry-run`` and ``enable`` need
the digest of ``show``. Real PostgreSQL; two connections and barriers. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import secret_bindings
from brain.core.connector_api import Source
from brain.core.secret_binding_policy import config_digest
from brain.operations import onboard, onboard_confirm, onboard_source
from brain.operations.onboard_confirm import CHANGED_TEXT, UNCONFIRMED_TEXT
from brain.operations.onboard_output_calc import SCHEDULES
from tests.operations.onboard_support import Desk, Outcome, bound
from tests.operations.support import AConn
from tests.operations.unconfirmed_support import (
    Held,
    at_the_load,
    client_edit,
    insert,
    marked,
    second_session,
    until_a_lock,
)

pytestmark = pytest.mark.anyio

A = {"url": "https://a.invalid", "token_ref": "placed"}
B = {"url": "https://b.invalid", "token_ref": "placed"}
HOURLY = "0 * * * *"
ACTS = ("bind", "dry-run", "enable")
EACH = pytest.mark.parametrize("act", ACTS)
WRONG = "0" * 64
# Where the act is held, with its row lock and before the mark goes: whoever waits for the lock
# comes in between if the comparison and the mark are in two transactions.
HELD: dict[str, tuple[Any, str]] = {
    "bind": (secret_bindings, "bind"),
    "dry-run": (onboard_confirm, "locked"),
    "enable": (onboard, "locked"),
}


async def draft(desk: Desk, conn: AConn, config: dict[str, Any] | None = None) -> UUID:
    return await insert(conn, "wiki", desk.type, config or A, schedule=HOURLY)


def plain(act: str, config: dict[str, Any]) -> dict[str, Any]:
    """Without the reference for ``enable``, which needs a binding for each."""
    return {"url": config["url"]} if act == "enable" else config


async def digest(desk: Desk) -> str:
    """The digest that ``show`` prints."""
    return str((await desk.ok("show", "wiki"))["digest"])


def argv(act: str, given: str) -> list[str]:
    return [act, "wiki", "--digest", given, *(bound("placed") if act == "bind" else [])]


async def state(desk: Desk) -> tuple[Any, ...]:
    """The address, whether it is on, whether it has a binding, whether the mark is there."""
    (found,) = await desk.rows(
        "SELECT config->>'url', enabled, EXISTS (SELECT 1 FROM source_secret_bindings AS b "
        "WHERE b.source_id = s.id), unconfirmed FROM sources AS s WHERE name = 'wiki'"
    )
    return found


def built_for(desk: Desk) -> list[str]:
    return [source.config["url"] for source in desk.connector.sources]


def text(found: Outcome) -> str:
    assert found.code == 3, (found.code, found.out, found.err)
    return str(found.json["refused"])


# --- the digest that the person saw ---------------------------------------------------------------


@EACH
async def test_with_the_digest_of_show_the_act_is_done(desk: Desk, aconn: AConn, act: str) -> None:
    """For a source with schedules too: the console's digest has them, that of ``show`` has not."""
    source_id = await draft(desk, aconn, plain(act, A))
    marks = []

    async def working(_: Source) -> None:
        marks.append(await marked(aconn, source_id))

    desk.connector.hook = working
    await desk.ok(*argv(act, await digest(desk)))
    assert await state(desk) == (A["url"], act == "enable", act == "bind", False)
    assert built_for(desk) == ([A["url"]] if act == "dry-run" else [])
    assert marks == ([False] if act == "dry-run" else [])  # it is gone while the connector works
    # It is gone for good.
    await desk.ok("unbind", "wiki")
    assert await marked(aconn, source_id) is False


@EACH
async def test_without_the_digest_or_with_another_it_is_refused(
    desk: Desk, aconn: AConn, act: str
) -> None:
    source_id = await draft(desk, aconn)
    if act != "bind":  # `bind` cannot be called without one
        assert await desk.refused(act, "wiki") == UNCONFIRMED_TEXT
    refused = await desk.refused(*argv(act, WRONG))
    assert refused == CHANGED_TEXT or act == "bind"
    assert desk.connector.sources == []
    assert await marked(aconn, source_id)


async def test_the_digest_is_compared_for_a_confirmed_source_too(desk: Desk) -> None:
    given = await desk.ready(config={"url": "https://a.invalid"}, enable=False)
    for act in ("dry-run", "enable"):
        assert await desk.refused(act, "wiki", "--digest", WRONG) == CHANGED_TEXT
        await desk.ok(act, "wiki", "--digest", given)
        await desk.ok(act, "wiki")


async def test_an_update_by_the_command_confirms_and_an_unbind_does_not(
    desk: Desk, aconn: AConn
) -> None:
    source_id = await draft(desk, aconn)
    await desk.ok("unbind", "wiki")
    assert await marked(aconn, source_id)
    await desk.ok("update", "wiki", desk.file(config=B))
    assert await marked(aconn, source_id) is False


# --- what a client writes meanwhile ---------------------------------------------------------------


@EACH
async def test_an_edit_before_the_act_has_its_lock_stops_it(
    desk: Desk, aconn: AConn, act: str
) -> None:
    source_id = await draft(desk, aconn, plain(act, A))
    given = await digest(desk)
    async with second_session(desk.url) as client:
        async with client.transaction():
            await onboard_source.locked(client, source_id)
            waiting = asyncio.create_task(desk.run(*argv(act, given), "--json"))
            await until_a_lock(aconn)
            await client_edit(client, source_id, plain(act, B), desk.settings)
        refused = text(await waiting)
    assert refused == CHANGED_TEXT or act == "bind"
    assert await state(desk) == (B["url"], False, False, True)
    assert desk.connector.sources == []


@EACH
async def test_an_edit_that_waits_for_the_act_finds_the_mark_gone(
    desk: Desk, aconn: AConn, act: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = await draft(desk, aconn, plain(act, A))
    given = await digest(desk)
    held = Held(monkeypatch, *HELD[act])
    marks = []

    async def client() -> None:
        async with second_session(desk.url) as conn, conn.transaction():
            marks.append((await onboard_source.locked(conn, source_id)).unconfirmed)

    doing = asyncio.create_task(desk.run(*argv(act, given), "--json"))
    await held.wait(doing)
    waiting = asyncio.create_task(client())
    await until_a_lock(aconn)
    held.release()
    found = await doing
    await waiting
    assert (found.code, marks) == (0, [False]), found.out
    assert await state(desk) == (A["url"], act == "enable", act == "bind", False)


@EACH
async def test_away_and_back_goes_through_for_what_was_seen(
    desk: Desk, aconn: AConn, act: str
) -> None:
    source_id = await draft(desk, aconn, plain(act, A))
    given = await digest(desk)
    for config in (B, A):
        await client_edit(aconn, source_id, plain(act, config), desk.settings, schedule=HOURLY)
    await desk.ok(*argv(act, given))
    assert (await state(desk))[0] == A["url"]
    assert await marked(aconn, source_id) is False


@pytest.mark.parametrize("what", ["the settings", "a schedule"])
async def test_an_edit_between_the_commit_and_the_load_stops_the_dry_run(
    desk: Desk, aconn: AConn, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = await draft(desk, aconn)
    given = await digest(desk)

    async def edit() -> None:
        async with second_session(desk.url) as other:  # the command has a loop of its own
            if what == "a schedule":
                await client_edit(other, source_id, A, desk.settings, schedule="1 * * * *")
            else:
                await client_edit(other, source_id, B, desk.settings, schedule=HOURLY)

    at_the_load(monkeypatch, edit)
    found = await desk.run(*argv("dry-run", given), "--json")
    assert text(found) == "the settings were changed since they were read"
    assert desk.connector.sources == []
    assert await marked(aconn, source_id) is False  # what the person saw was confirmed


async def test_a_source_that_was_removed_is_removed_before_it_is_changed(
    desk: Desk, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = await draft(desk, aconn)
    given = await digest(desk)

    async def remove() -> None:
        async with second_session(desk.url) as other:
            await client_edit(other, source_id, B, desk.settings)
            await other.execute(
                "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s",
                (source_id,),
            )

    at_the_load(monkeypatch, remove)
    refused = text(await desk.run(*argv("dry-run", given), "--json"))
    assert "removed" in refused
    assert "changed" not in refused
    assert desk.connector.sources == []


# --- what `show` prints ---------------------------------------------------------------------------

TRICK = "x base_url=https://wiki.example.org"
LINES = "a\nunconfirmed: false\u202e\u001b[2K"


async def test_show_prints_what_the_person_has_to_look_at(desk: Desk, aconn: AConn) -> None:
    await draft(desk, aconn, {**A, "note": TRICK, "other": LINES, "password": "canary"})
    found = await desk.ok("show", "wiki")
    assert found["unconfirmed"] is True
    assert found["settings"] == {**A, "note": TRICK, "other": LINES, "password": None}
    assert found["review"]["access"] == [{"code": "unknown_type", "where": None}]
    assert [each["use"] for each in found["review"]["credentials"]] == ["first"]

    lines = (await desk.run("show", "wiki")).out
    assert "canary" not in lines
    assert lines.isascii()
    assert "\x1b" not in lines
    shown = [line for line in lines.splitlines() if "base_url" in line]
    assert len(shown) == 1
    assert json.loads(shown[0].removeprefix("settings: ")) == found["settings"]
    assert "unconfirmed: true" in lines.splitlines()
    assert "unconfirmed: false" not in lines.splitlines()
    looks = [line for line in lines.splitlines() if line.startswith("review ")]
    assert looks[0] == "review addresses: -"
    entries = [line.partition(": ")[2] for line in looks if line.startswith("review credentials:")]
    assert [json.loads(each) for each in entries] == found["review"]["credentials"]
    assert "review more: 0" in looks


async def test_each_address_is_a_line_of_json(desk: Desk, aconn: AConn) -> None:
    config = {"seeds": [{"url": "https://a.example.org/"}, {"url": f"{TRICK}\u2028"}]}
    await insert(aconn, "site", "web", config)
    found = await desk.ok("show", "site")
    lines = (await desk.run("show", "site")).out.splitlines()
    looks = [line.partition(": ")[2] for line in lines if line.startswith("review addresses: ")]
    assert [json.loads(each) for each in looks] == found["review"]["addresses"]
    assert [each["understood"] for each in found["review"]["addresses"]] == [False, True]


@pytest.mark.parametrize(
    ("schedule", "reconcile_schedule"),
    [(HOURLY, "5 1 * * *"), (HOURLY, None), (None, "5 1 * * *"), (None, None)],
)
async def test_show_prints_the_schedules_that_a_client_chose(
    desk: Desk, aconn: AConn, schedule: str | None, reconcile_schedule: str | None
) -> None:
    source_id = await draft(desk, aconn)
    query = "UPDATE sources SET schedule = %s, reconcile_schedule = %s WHERE id = %s"
    before = await digest(desk)
    await aconn.execute(query.encode(), (schedule, reconcile_schedule, source_id))
    found = await desk.ok("show", "wiki")
    assert (found["schedule"], found["reconcile_schedule"]) == (schedule, reconcile_schedule)
    assert found["digest"] == before == config_digest(desk.type, A)  # of the settings alone
    lines = (await desk.run("show", "wiki")).out.splitlines()
    for key, value in (("schedule", schedule), ("reconcile_schedule", reconcile_schedule)):
        assert [line for line in lines if line.startswith(f"{key}: ")] == [
            f"{key}: {json.dumps(value)}"
        ]


async def test_a_schedule_makes_no_line_of_its_own(desk: Desk, aconn: AConn) -> None:
    """Whatever the table holds: the writers check a schedule, the table does not."""
    source_id = await draft(desk, aconn)
    wrong = f"0 * * * *\ndigest: {WRONG}\u2028x digest={WRONG}\u202e"
    await aconn.execute("UPDATE sources SET schedule = %s WHERE id = %s", (wrong, source_id))
    out = (await desk.run("show", "wiki")).out
    assert out.isascii()
    (line,) = [each for each in out.splitlines() if WRONG in each]
    assert json.loads(line.removeprefix("schedule: ")) == wrong
    assert (await desk.ok("show", "wiki"))["schedule"] == wrong


async def test_a_confirmed_source_is_shown_as_before(desk: Desk) -> None:
    await desk.ready(config=A, enable=False)
    found = await desk.ok("show", "wiki")
    assert not {"unconfirmed", "settings", "review", *SCHEDULES} & set(found)
    assert "review" not in (await desk.run("show", "wiki")).out
