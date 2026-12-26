"""The state of a source at the command (``docs/work/M13-40.md`` criteria 1 and 9, decision 7):
``show`` prints it and says when a credential that somebody entered is not approved, and ``bind``
compares it. Real PostgreSQL and a real directory for credentials; synthetic data only."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.source_secret_names_policy import source_secret_name
from brain.operations import onboard_source
from brain.operations.onboard_commands import STORED_NOTE, UNAPPROVED_NOTE
from tests.operations.console_write_support import Bench, BlockedCall, make_bench, until
from tests.operations.onboard_support import Desk, bound
from tests.operations.shown_state_support import FOR_B, A, B, away_and_back, held
from tests.operations.unconfirmed_support import second_session, until_a_lock

pytestmark = pytest.mark.anyio
Json = dict[str, Any]
MOUNTED = "wiki_token"


class Wiki:
    """A source with a mounted credential, one that is entered in the console, or both."""

    def __init__(self, desk: Desk, own: str) -> None:
        self.desk, self.own = desk, own

    def config(self, *names: str, page: int = 1) -> Json:
        return {"page": page, "refs": [{"token_ref": name} for name in names]}

    async def update(self, *names: str, page: int = 1) -> None:
        await self.desk.ok("update", "wiki", self.desk.file("wiki", self.config(*names, page=page)))

    async def show(self) -> Json:
        return await self.desk.ok("show", "wiki")

    def binding(self, shown: Json, *names: str, state: str | None = None) -> tuple[str, ...]:
        option = () if state is None else ("--source-state", state)
        return "bind", "wiki", "--digest", shown["digest"], *bound(*names), *option

    async def bind(self, shown: Json, *names: str) -> None:
        await self.desk.ok(*self.binding(shown, *names, state=shown["source_state"]))


@pytest.fixture
async def bench(
    desk: Desk, db_url: str, aconn: psycopg.AsyncConnection[Any], tmp_path: Path
) -> Bench:
    """The console beside the command, with directories of its own."""
    base = tmp_path / "console"
    base.mkdir()
    made = await make_bench(db_url, aconn, base)
    desk.setting("source_secrets_dir", str(made.entered))  # the volume that both have
    return made


@pytest.fixture
async def wiki(desk: Desk, bench: Bench) -> Wiki:
    await desk.ok("add", desk.file("wiki"))
    return Wiki(desk, source_secret_name((await desk.source()).id, "token"))


# --- show -----------------------------------------------------------------------------------------


async def test_show_prints_the_state_that_the_console_answers(desk: Desk, bench: Bench) -> None:
    source = await bench.approve(await bench.store(await bench.add("wiki", A)))
    assert (await desk.ok("show", "wiki"))["source_state"] == source["source_state"]
    source = await bench.edited(source, B)
    found = await desk.run("show", "wiki")
    assert source["source_state"] in found.out
    assert UNAPPROVED_NOTE in found.out


async def test_the_note_is_there_while_no_approval_covers_an_entered_credential(
    wiki: Wiki,
) -> None:
    async def noted() -> bool:
        shown = await wiki.show()
        assert shown.get("note", UNAPPROVED_NOTE) == UNAPPROVED_NOTE
        return "note" in shown

    assert not await noted()  # no credential
    await wiki.update(MOUNTED)
    assert not await noted()  # a mounted one that nobody has bound
    await wiki.update(MOUNTED, wiki.own)
    assert await noted()  # never bound
    await wiki.bind(await wiki.show(), MOUNTED)
    assert await noted()  # bound without this name
    await wiki.bind(await wiki.show(), MOUNTED, wiki.own)
    assert not await noted()
    await wiki.bind(await wiki.show(), wiki.own)
    assert not await noted()  # the mounted one is missing in it, and `bound` says so
    await wiki.update(MOUNTED, wiki.own, page=2)
    assert await noted()  # bound for other settings
    await wiki.update(MOUNTED, wiki.own)
    assert not await noted()  # nobody has bound another since: the approval counts again


async def test_a_removed_source_has_no_note(desk: Desk, bench: Bench) -> None:
    source = await bench.add("wiki", A)
    assert (await desk.ok("show", "wiki"))["note"] == UNAPPROVED_NOTE
    await bench.ok("DELETE", f"/{source['id']}")
    assert "note" not in await desk.ok("show", "wiki")


async def test_the_name_of_another_source_is_no_credential_of_this_one(
    desk: Desk, bench: Bench
) -> None:
    """Nobody can enter one for it here, so the note would lead nowhere. SQL wrote the row."""
    await bench.add("wiki", A)
    other = f'{{"token_ref": "{source_secret_name(uuid4(), "token")}"}}'
    await bench.rows("UPDATE sources SET config = %s::jsonb", other)
    assert "note" not in await desk.ok("show", "wiki")


# --- bind -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("both", [False, True], ids=["entered", "entered and mounted"])
async def test_an_entered_credential_needs_the_state(wiki: Wiki, both: bool) -> None:
    names = (wiki.own, MOUNTED) if both else (wiki.own,)
    await wiki.update(*names)
    shown = await wiki.show()
    found = await wiki.desk.run(*wiki.binding(shown, *names), "--json")
    assert (found.code, found.json["code"]) == (3, "invalid")
    assert "`--source-state`" in found.json["refused"]
    assert "`show`" in found.json["refused"]
    await wiki.desk.refused(*wiki.binding(shown, *names))  # nothing is written
    # Changed and changed back: an old one.
    await wiki.update(*names, page=2)
    await wiki.update(*names)
    assert (await wiki.show())["digest"] == shown["digest"]
    for state in (shown["source_state"], "0" * 64, ""):
        found = await wiki.desk.run(*wiki.binding(shown, *names, state=state), "--json")
        assert (found.code, found.json["code"]) == (3, "changed")
        assert "run `show`" in await wiki.desk.refused(*wiki.binding(shown, *names, state=state))
    assert await wiki.desk.rows("SELECT 1 FROM source_secret_bindings") == []
    await wiki.bind(await wiki.show(), *names)
    assert (await wiki.show())["binding"] == "current"


async def test_a_mounted_credential_does_not_need_it_and_it_is_compared_when_given(
    wiki: Wiki,
) -> None:
    await wiki.update(MOUNTED)
    old = await wiki.show()
    await wiki.update(MOUNTED, page=2)
    await wiki.update(MOUNTED)
    binding = wiki.binding(old, MOUNTED, state=old["source_state"])
    assert "run `show`" in await wiki.desk.refused(*binding)
    await wiki.desk.ok(*wiki.binding(old, MOUNTED))
    await wiki.bind(await wiki.show(), MOUNTED)


async def test_the_state_of_another_source_is_not_taken(desk: Desk, bench: Bench) -> None:
    source = await bench.store(await bench.add("wiki", A))
    other = await bench.store(await bench.add("other", A))
    await bench.rows("UPDATE sources SET updated_at = now()")
    states = [(await desk.ok("show", each))["source_state"] for each in ("wiki", "other")]
    assert len(set(states)) == 2
    own = source_secret_name(UUID(source["id"]), "token")
    digest = (await desk.ok("show", "wiki"))["digest"]
    taken = ("bind", "wiki", "--digest", digest, "--secret", own, "--source-state")
    assert "run `show`" in await desk.refused(*taken, states[1])
    await desk.ok(*taken, states[0])
    assert (await bench.detail(source))["credential_state"] == "ready"
    assert (await bench.detail(other))["credential_state"] != "ready"


@pytest.mark.parametrize("approved", [True, False], ids=["approved before", "not approved"])
@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
async def test_what_an_old_show_said_does_not_approve_the_credential_of_somebody_else(
    desk: Desk, bench: Bench, approved: bool, on: bool
) -> None:
    """Criterion 1 by the command."""
    source = await bench.approve(await bench.store(await bench.add("wiki", A)))
    if on:
        source = (await bench.post(source, "enable"))["source"]
    if not approved:
        source = (await bench.post(source, "unapprove"))["source"]
    shown = await desk.ok("show", "wiki")
    await away_and_back(bench, source)
    own = source_secret_name(UUID(source["id"]), "token")
    command = ("bind", "wiki", "--digest", shown["digest"], "--secret", own, "--source-state")
    assert "run `show`" in await desk.refused(*command, shown["source_state"])
    assert list(held(bench).values()) == [FOR_B]
    assert await bench.job_reads(source) is None
    # The control: whoever looks at it now may approve it.
    now = await desk.ok("show", "wiki")
    assert (now["digest"], now["note"]) == (shown["digest"], UNAPPROVED_NOTE)
    await desk.ok(*command, now["source_state"])
    assert await bench.job_reads(source) == FOR_B


async def test_the_scene_commits_while_the_command_waits_for_the_row(
    desk: Desk, bench: Bench
) -> None:
    """Mutation: the state of the row as it was before the lock."""
    source = await bench.store(await bench.add("wiki", A))
    shown = await desk.ok("show", "wiki")
    own = source_secret_name(UUID(source["id"]), "token")
    command = ("bind", "wiki", "--digest", shown["digest"], "--secret", own, "--source-state")
    async with second_session(bench.url) as other:
        async with other.transaction():
            await onboard_source.locked(other, UUID(source["id"]))
            waits = asyncio.create_task(desk.run(*command, shown["source_state"], "--json"))
            await until_a_lock(bench.conn)
            await other.execute("UPDATE sources SET updated_at = now()")
        found = await waits
    assert (found.code, found.json["code"]) == (3, "changed")
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []


# --- which credential is stored (``docs/work/M13-41.md`` criterion 2) -----------------------------


def command(source: Json, shown: Json, *names: str) -> tuple[str, ...]:
    """``bind`` as somebody types it from what ``show`` printed."""
    own = source_secret_name(UUID(source["id"]), "token")
    each = [part for name in names or (own,) for part in ("--secret", name)]
    options = ("--digest", shown["digest"], "--source-state", shown["source_state"])
    return "bind", "wiki", *options, *each


async def test_a_value_that_was_stored_since_show_is_not_bound(desk: Desk, bench: Bench) -> None:
    source = await bench.store(await bench.add("wiki", A))
    shown = await desk.ok("show", "wiki")
    source = await bench.store(source, FOR_B)
    assert "run `show`" in await desk.refused(*command(source, shown))
    assert await bench.job_reads(source) is None
    now = await desk.ok("show", "wiki")
    assert now["source_state"] == source["source_state"] != shown["source_state"]
    await desk.ok(*command(source, now))
    assert await bench.job_reads(source) == FOR_B


async def test_a_store_that_commits_while_the_command_waits_for_the_row(
    desk: Desk, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.store(await bench.add("wiki", A))
    shown = await desk.ok("show", "wiki")
    blocked = BlockedCall(monkeypatch, "rename")
    store = asyncio.create_task(bench.store(source, FOR_B))
    await until(blocked.entered.is_set)
    waits = asyncio.create_task(desk.run(*command(source, shown), "--json"))
    await until_a_lock(bench.conn)
    blocked.release()
    await store
    found = await waits
    assert (found.code, found.json["code"]) == (3, "changed")
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []


async def test_show_says_since_when_each_entered_credential_is_stored(
    desk: Desk, bench: Bench
) -> None:
    source = await bench.add("wiki", {**A, "other_ref": "console:other", "file_ref": MOUNTED})
    assert (await desk.ok("show", "wiki"))["stored"] == [
        {"name": source_secret_name(UUID(source["id"]), field), "stored_at": None}
        for field in ("other", "token")
    ]
    source = await bench.store(source)
    (told,) = [each for each in source["references"] if each["name"] == "console:token"]
    other, token = (await desk.ok("show", "wiki"))["stored"]
    assert (other["stored_at"], token["stored_at"]) == (None, told["stored_at"])
    assert told["stored_at"] in (await desk.run("show", "wiki")).out
    # One that the settings do not name any more is stored all the same.
    await bench.edited(source, {"url": A["url"]})
    assert (await desk.ok("show", "wiki"))["stored"] == [token]


@pytest.mark.parametrize("there", ["unset", "unreadable"])
async def test_without_a_directory_no_entered_credential_is_bound(
    desk: Desk, bench: Bench, there: str
) -> None:
    source = await bench.store(await bench.add("wiki", {**A, "file_ref": MOUNTED}))
    seen = await desk.ok("show", "wiki")
    absent = None if there == "unset" else str(bench.entered / "absent")
    desk.setting("source_secrets_dir", absent)
    shown = await desk.ok("show", "wiki")
    assert shown["stored"] == STORED_NOTE
    assert STORED_NOTE in (await desk.run("show", "wiki")).out
    own = source_secret_name(UUID(source["id"]), "token")
    for state in (seen, shown):
        for names in ((own,), (own, MOUNTED)):
            found = await desk.run(*command(source, state, *names), "--json")
            assert (found.code, found.json["code"]) == (3, "credential_entry_off")
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []
    # A file of the deployment needs no such directory, with the state that was shown or none.
    assert "run `show`" in await desk.refused(*command(source, seen, MOUNTED))
    await desk.ok(*command(source, shown, MOUNTED))
    await desk.ok("bind", "wiki", "--digest", shown["digest"], "--secret", MOUNTED)


async def test_show_has_no_sentence_where_nothing_was_ever_entered(desk: Desk) -> None:
    await desk.ok("add", desk.file("plain", {"file_ref": MOUNTED}))
    assert (await desk.ok("show", "plain"))["stored"] == []
