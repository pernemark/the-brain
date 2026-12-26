"""The console switches on and tests only the settings the page has (M13-26). Real PostgreSQL and a
real directory; every answer passes the contract check. Synthetic data only.

A second session is another request to the app, or another connection. Nothing here waits for a
time: a race is a change made at one named step, or a wait for a row lock."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest

from brain.core import secret_refs
from brain.core.secret_ahead import SecretThreads
from brain.operations import console_reads, dry_run, onboard_source
from tests.operations.console_support import ActiveConnections, Before, BlockedListing
from tests.operations.console_write_support import VALUE, Bench, posted, seen, stated
from tests.operations.support import NOW, UNAVAILABLE_BODY, run
from tests.operations.test_console_cost import Counted
from tests.operations.test_console_unreadable import FORMS, spoil
from tests.operations.test_console_writes import waits_for_a_lock

pytestmark = pytest.mark.anyio

CHANGED = (409, "changed", None)
BOTH = pytest.mark.parametrize("action", ["enable", "test"])
SOURCES = pytest.mark.parametrize("credential", [False, True], ids=["none", "approved"])
A = "https://a.invalid"
B = "https://b.invalid"


def config(credential: bool, url: str) -> dict[str, Any]:
    return {"url": url, **({"credential_ref": "console:token"} if credential else {})}


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of every secret file a source's reader opens."""
    names: list[str] = []
    entered, placed = secret_refs.read_source_secret_file, secret_refs.read_secret_file

    def of_the_console(settings: Any, source_id: UUID, name: str) -> str:
        names.append(name)
        return entered(settings, source_id, name)

    def of_the_operator(directory: Any, name: str) -> str:
        names.append(name)
        return placed(directory, name)

    monkeypatch.setattr(secret_refs, "read_source_secret_file", of_the_console)
    monkeypatch.setattr(secret_refs, "read_secret_file", of_the_operator)
    return names


async def make(bench: Bench, credential: bool, *, on: bool = False) -> dict[str, Any]:
    """A source for address A that only its digest can stop."""
    held = config(credential, A)
    source: dict[str, Any] = (
        await bench.ready("wiki", held) if credential else await bench.add("wiki", held)
    )
    if on:
        source = (await bench.post(source, "enable"))["source"]
    return source


async def elsewhere(bench: Bench, source: dict[str, Any]) -> dict[str, Any]:
    """A second session changes the address to B, and approves it."""
    changed = await bench.edited(source, config("credential_ref" in source["settings"], B))
    return await bench.approve(changed) if changed["references"] else changed


async def is_on(bench: Bench) -> bool:
    ((enabled,),) = await bench.rows("SELECT enabled FROM sources WHERE name = 'wiki'")
    return bool(enabled)


def addresses(bench: Bench) -> list[str]:
    """The address of each source that a connector was called with."""
    return [source.config["url"] for source in bench.connector.sources]


# --- criterion 1: changed in between --------------------------------------------------------------


@SOURCES
@BOTH
async def test_settings_that_were_changed_are_not_switched_on_or_tested(
    bench: Bench, credential: bool, action: str, opened: list[str]
) -> None:
    first = await make(bench, credential)
    current = await elsewhere(bench, first)
    path = f"/{first['id']}/{action}"
    assert await bench.refused("POST", path, posted(first, action)) == CHANGED
    assert (await is_on(bench), bench.connector.sources, opened) == (False, [], [])
    found = await bench.post(current, action)
    if action == "enable":
        assert (found["source"]["state"], addresses(bench)) == ("on", [])
        assert await is_on(bench)
    else:
        assert found["report"]["passed"] is True
        assert addresses(bench) == [B]
        assert bench.connector.read == ([VALUE] if credential else [])
        assert len(opened) == credential  # the control of the list of opened files


@pytest.mark.parametrize("schedule", ["schedule", "reconcile_schedule"])
@BOTH
async def test_a_changed_schedule_counts_too(bench: Bench, schedule: str, action: str) -> None:
    source = await bench.add("wiki", {"url": A})
    await bench.edited(source, {"url": A}, **{schedule: "0 1 * * *"})
    assert (
        await bench.refused("POST", f"/{source['id']}/{action}", posted(source, action)) == CHANGED
    )


async def test_a_source_that_is_on_is_compared_too(bench: Bench) -> None:
    source = await make(bench, True, on=True)
    current = await elsewhere(bench, source)
    path = f"/{source['id']}/enable"
    assert await bench.refused("POST", path, stated(source)) == CHANGED
    before = await bench.everything()
    assert (await bench.post(current, "enable"))["source"]["state"] == "on"
    assert await bench.everything() == before  # on already: no write


async def test_changed_comes_before_every_other_refusal_but_removed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", {"credential_ref": "console:token"})
    old, path = {"expected_digest": "0" * 64}, f"/{source['id']}"
    enable = {**stated(source), **old}
    assert await bench.refused("POST", f"{path}/enable", enable) == CHANGED  # and not `not_ready`
    # The directory is listed before the comparison: accepted (docs/work/M13-26.md, amendment 4).
    absent = bench.rebuilt(source_secrets_dir=bench.entered / "absent")
    off = (409, "credential_entry_off", None)
    assert await absent.refused("POST", f"{path}/test", old) == off
    await bench.rows("UPDATE sources SET connector_type = 'gone'")
    assert await bench.refused("POST", f"{path}/test", old) == CHANGED  # and not `invalid`
    await bench.ok("DELETE", path)
    for action, body in (("enable", enable), ("test", old)):
        found = await bench.refused("POST", f"{path}/{action}", body)
        assert found == (409, "removed", None)
    assert bench.connector.sources == []


# --- criterion 2: races ---------------------------------------------------------------------------


@SOURCES
async def test_a_switch_on_that_waited_for_an_edit_is_changed(
    bench: Bench, credential: bool
) -> None:
    """Mutation: compared before the lock, the digest is still the current one."""
    source = await make(bench, credential)
    other = await bench.connection()
    async with other:
        async with other.transaction():
            await onboard_source.locked(other, UUID(source["id"]))
            waiting = asyncio.create_task(
                bench.send("POST", f"/{source['id']}/enable", stated(source))
            )
            await waits_for_a_lock(bench)
            await other.execute("UPDATE sources SET schedule = '0 1 * * *'")
        assert (await waiting).json()["error"]["code"] == "changed"
    assert not await is_on(bench)


def at_the_load(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[object]], when: str
) -> None:
    """Commit ``change`` once, directly before or after the dry run loads its row."""
    real, todo = onboard_source.load, [change]

    async def loads(*args: Any) -> Any:
        if when == "before" and todo:
            await todo.pop()()
        loaded = await real(*args)
        if todo:
            await todo.pop()()
        return loaded

    monkeypatch.setattr("brain.operations.dry_run.load", loads)


@SOURCES
async def test_an_edit_before_the_row_is_loaded_stops_the_test(
    bench: Bench, credential: bool, monkeypatch: pytest.MonkeyPatch, opened: list[str]
) -> None:
    """The first read of the request saw A, and the row the connector would get is that of B."""
    source = await make(bench, credential)
    at_the_load(monkeypatch, lambda: elsewhere(bench, source), "before")
    response = await bench.send("POST", f"/{source['id']}/test", seen(source))
    assert response.json()["error"]["code"] == "changed"
    assert (bench.connector.sources, opened) == ([], [])
    assert (await bench.detail(source))["settings"]["url"] == B  # the control: it was changed


@SOURCES
async def test_an_edit_after_the_row_is_loaded_does_not_reach_the_connector(
    bench: Bench, credential: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: compared with another reading of the row, this is `changed`. With a credential it
    is, since M12-66: its file is read after the row, so the row is compared again after the
    file."""
    source = await make(bench, credential)
    at_the_load(monkeypatch, lambda: elsewhere(bench, source), "after")
    if credential:
        response = await bench.send("POST", f"/{source['id']}/test", seen(source))
        assert response.json()["error"]["code"] == "changed"
        assert addresses(bench) == []
        return
    report = (await bench.post(source, "test"))["report"]
    assert report["passed"] is True
    assert addresses(bench) == [A]
    assert (await bench.detail(source))["settings"]["url"] == B


@pytest.mark.parametrize(("when", "credential"), [("before", False), ("after", True)])
async def test_a_source_removed_before_the_row_is_loaded_is_removed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, when: str, credential: bool
) -> None:
    """Also when it was changed before, and at the second look of a source with a credential."""
    source = await make(bench, credential)

    async def gone() -> None:
        await elsewhere(bench, source)
        await bench.ok("DELETE", f"/{source['id']}")

    at_the_load(monkeypatch, gone, when)
    response = await bench.send("POST", f"/{source['id']}/test", seen(source))
    assert response.json()["error"]["code"] == "removed"
    assert bench.connector.sources == []


async def test_the_row_is_loaded_once_and_the_digest_goes_with_the_test(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await make(bench, False)
    loads: list[object] = []
    real_load, real_run = onboard_source.load, dry_run.dry_run

    async def counted(*args: Any) -> Any:
        loads.append(args[1])
        return await real_load(*args)

    given: list[dict[str, Any]] = []

    async def noted(*args: Any, **kwargs: Any) -> Any:
        given.append(kwargs)
        return await real_run(*args, **kwargs)

    monkeypatch.setattr("brain.operations.dry_run.load", counted)
    monkeypatch.setattr("brain.operations.console_dry_run.dry_run", noted)
    await bench.post(source, "test")
    assert loads == [UUID(source["id"])]
    [arguments] = given
    assert isinstance(arguments.pop("threads"), SecretThreads)  # M12-66
    assert arguments == seen(source)


# --- criterion 3: the body ------------------------------------------------------------------------


@BOTH
async def test_without_exactly_a_digest_nothing_is_done(
    bench: Bench, action: str, opened: list[str]
) -> None:
    source = await make(bench, True)
    path = f"/{source['id']}/{action}"
    others: list[object] = [None, 0, 1, "true", []]
    for body in (
        {},
        {**posted(source, action), "other": 1},
        {"digest": source["settings_digest"]},
        {**posted(source, action), "expected_digest": None},
        {**posted(source, action), "expected_digest": 7},
        {**posted(source, action), "expected_digest": [source["settings_digest"]]},
        *({**posted(source, action), "unconfirmed_shown": wrong} for wrong in others),
    ):
        assert await bench.refused("POST", path, body) == (422, "invalid", None), body
    for text in ("", source["settings_digest"].upper(), source["settings_digest"] + " "):
        body = {**posted(source, action), "expected_digest": text}
        assert await bench.refused("POST", path, body) == CHANGED
    assert (await is_on(bench), bench.connector.sources, opened) == (False, [], [])


async def test_the_stop_a_sync_and_a_removal_are_held_back_by_no_digest(bench: Bench) -> None:
    source = await make(bench, True, on=True)
    await elsewhere(bench, source)
    assert (await bench.post(source, "sync"))["queued"] is True
    for action in ("sync", "disable"):
        found = await bench.refused("POST", f"/{source['id']}/{action}", seen(source))
        assert found == (422, "invalid", None)
    assert posted(source, "disable") == {}
    assert (await bench.post(source, "disable"))["source"]["state"] == "draft"
    assert not await is_on(bench)
    assert (await bench.ok("DELETE", f"/{source['id']}"))["source"]["state"] == "removed"


# --- criterion 4: the list ------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["integer", "fraction"])
async def test_the_list_has_the_digest_of_the_detail_in_every_state(
    bench: Bench, form: str
) -> None:
    held = {"credential_ref": "console:token", "spaces": [{"key": "é"}]}
    for name in ("draft", "on", "off", "removed", "bad on", "bad off", "bad removed"):
        source = await bench.ready(name, held, on=not name.endswith("draft"))
        if name.endswith("off"):
            await run(bench.conn, UUID(source["id"]), "backfill", "succeeded", NOW)
            await bench.post(source, "disable")
        if name.endswith("removed"):
            await bench.ok("DELETE", f"/{source['id']}")
        if name.startswith("bad"):
            await spoil(bench, source, FORMS[form])
    await bench.add("missing", held, schedule="0 * * * *")
    await bench.edited(await bench.ready("outdated", held), {**held, "n": 1})
    listed = {each["name"]: each for each in (await bench.ok("GET", ""))["sources"]}
    assert len(listed) == 9
    digests = set()
    for name, source in listed.items():
        assert name.removeprefix("bad ") in (source["state"], source["credential_state"])
        response = await bench.send("GET", f"/{source['id']}")
        if name.startswith("bad"):
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
            assert (source["settings_digest"], source["credential_state"]) == (None, "outdated")
        elif name == "removed":  # the list does not read its settings (M13-28 decision 6)
            assert response.json()["source"]["settings_digest"]
            assert (source["settings_digest"], source["credential_state"]) == (None, "outdated")
        else:
            assert source["settings_digest"] == response.json()["source"]["settings_digest"]
            digests.add(source["settings_digest"])
    assert len(digests) == 5  # each holds a credential name of its own
    # The digest of the list is the one that `enable` and `test` take.
    assert (await bench.post(listed["off"], "test"))["report"]["passed"] is True
    assert (await bench.post(listed["off"], "enable"))["source"]["state"] == "on"


async def test_the_list_makes_the_same_statements_for_one_source_and_for_fifty(
    bench: Bench,
) -> None:
    made: list[tuple[Any, Any]] = []
    connections = ActiveConnections(bench.url, wrap=lambda conn: Counted(conn, made))
    counted = bench.rebuilt(connections=connections)
    counts: list[int] = []
    for number in (1, 50):
        for n in range(len(counts), number):
            await bench.add(f"s{number}-{n}", {"n": n})
        made.clear()
        found = (await counted.ok("GET", ""))["sources"]
        assert len({each["settings_digest"] for each in found}) == number
        counts.append(len(made))
    assert counts[0] == counts[1] > 0


async def test_the_list_shows_the_state_and_the_digest_of_one_moment(bench: Bench) -> None:
    """The settings and the switch change after the list's first statement."""
    before = await bench.add("wiki", {"url": A})

    async def change() -> None:
        await bench.post(await bench.edited(before, {"url": B}), "enable")

    connections = ActiveConnections(
        bench.url, wrap=lambda conn: Before(conn, "source_secret_bindings", change)
    )
    (shown,) = (await bench.rebuilt(connections=connections).ok("GET", ""))["sources"]
    assert (shown["state"], shown["settings_digest"]) == ("draft", before["settings_digest"])
    (now,) = (await bench.ok("GET", ""))["sources"]
    assert now["state"] == "on"
    assert now["settings_digest"] != before["settings_digest"]


async def test_a_hung_directory_leaves_the_digests_in_the_list(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await make(bench, True)
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 0.2)
    blocked = BlockedListing(monkeypatch)
    try:
        (listed,) = (await bench.ok("GET", ""))["sources"]
    finally:
        blocked.release()
    assert listed["credential_state"] == "missing"
    assert listed["settings_digest"] == source["settings_digest"]
