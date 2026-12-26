"""The mark of settings that nobody has confirmed goes only for what the person was shown: the acts
of the console (``docs/work/M13-28.md`` decision 1, criterion 2). Real PostgreSQL and a real
directory; two connections and barriers, no waiting for a time. Synthetic data only."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import source_confirmation, sources
from brain.core.catalog.errors import CatalogError
from brain.core.connector_api import Source
from brain.core.secret_binding_policy import config_digest
from brain.operations import (
    console_actions,
    console_write_routes,
    onboard,
    onboard_source,
    onboard_stop,
)
from brain.operations.console_actions import Actions, Ask
from brain.operations.onboard_confirm import confirmed, reviewed
from brain.operations.operator_access import CONSOLE, MCP
from tests.operations.console_support import own
from tests.operations.console_write_support import VALUE, Bench, shown, shown_for_a_test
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

A = "https://a.invalid"
B = "https://b.invalid"
CHANGED = (409, "changed", None)
SHOWN = "unconfirmed_shown"
UPDATED = "SELECT updated_at FROM sources WHERE id = %s"


@dataclass(frozen=True)
class Act:
    """One act of a person: its request, the settings it needs, and where it is held with its
    row lock. ``test`` is held before the comparison: whoever waits for the lock comes in between
    if the comparison and the mark are in two transactions."""

    method: str
    path: str
    body: Callable[[dict[str, Any]], dict[str, Any]]
    ref: str | None = None
    held: tuple[Any, str] = (Actions, "done")


ACTS = {
    "edit": Act(
        "PUT",
        "",
        lambda source: {
            **shown(source),
            "schedule": None,
            "reconcile_schedule": None,
            "settings": {**source["settings"], "n": 1},
        },
    ),
    "credential": Act(
        "PUT", "/credentials/token", lambda source: {**shown(source), "value": VALUE}, "console"
    ),
    "approve": Act(
        "POST", "/approve", lambda source: {**shown(source), "references": ["placed"]}, "placed"
    ),
    "test": Act("POST", "/test", shown_for_a_test, held=(console_actions, "locked")),
    "enable": Act("POST", "/enable", shown),
}
EACH = pytest.mark.parametrize("name", ACTS)


def config(source_id: UUID, act: Act, url: str) -> dict[str, Any]:
    refs = {"console": own(source_id), "placed": "placed"}
    return {"url": url, **({} if act.ref is None else {"token_ref": refs[act.ref]})}


async def draft(bench: Bench, act: Act, **more: Any) -> dict[str, Any]:
    """What the client added, for address A; as the person reads it."""
    source_id = uuid4()
    held = config(source_id, act, A)
    await insert(bench.conn, "wiki", bench.type, held, source_id=source_id, **more)
    source: dict[str, Any] = (await bench.ok("GET", f"/{source_id}"))["source"]
    assert source["unconfirmed"] is True
    return source


async def do(bench: Bench, act: Act, source: dict[str, Any]) -> Any:
    """The status, and the body of the answer."""
    path = f"/{source['id']}{act.path}"
    response = await bench.send(act.method, path, act.body(source))
    return response.status_code, response.json()


async def state(bench: Bench, source_id: UUID) -> tuple[Any, ...]:
    """The address, whether it is on, whether it has a binding, the entered files."""
    ((url, enabled, bound),) = await bench.rows(
        "SELECT config->>'url', enabled, EXISTS (SELECT 1 FROM source_secret_bindings AS b "
        "WHERE b.source_id = s.id) FROM sources AS s WHERE id = %s",
        source_id,
    )
    return url, enabled, bound, bench.files()


def built_for(bench: Bench) -> list[str]:
    """The address of each source that a connector was called with."""
    return [source.config["url"] for source in bench.connector.sources]


@EACH
async def test_an_edit_before_the_act_has_its_lock_is_changed(bench: Bench, name: str) -> None:
    act = ACTS[name]
    source = await draft(bench, act)
    source_id = UUID(source["id"])
    async with second_session(bench.url) as client:
        async with client.transaction():
            await onboard_source.locked(client, source_id)
            waiting = asyncio.create_task(do(bench, act, source))
            await until_a_lock(bench.conn)
            await client_edit(client, source_id, config(source_id, act, B), bench.settings)
        status, body = await waiting
    assert (status, body["error"]["code"]) == (409, "changed")
    assert await state(bench, source_id) == (B, False, False, [])
    assert bench.connector.sources == []
    assert await marked(bench.conn, source_id)


@EACH
async def test_an_edit_that_waits_for_the_act_finds_the_mark_gone(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For ``test`` the edit gets the lock before the dry run loads its row, and writes after that:
    the connector works with the address that the person saw while the row already has another."""
    act = ACTS[name]
    source = await draft(bench, act)
    source_id = UUID(source["id"])
    held = Held(monkeypatch, *act.held)
    loaded = asyncio.Event()
    if name != "test":
        loaded.set()
    load, marks = onboard_source.load, []

    async def loads(*args: Any) -> Any:
        found = await load(*args)
        loaded.set()
        return found

    async def client() -> None:
        async with second_session(bench.url) as conn, conn.transaction():
            marks.append((await onboard_source.locked(conn, source_id)).unconfirmed)
            await loaded.wait()
            await client_edit(conn, source_id, config(source_id, act, B), bench.settings)

    async def after_the_edit(_: Source) -> None:
        await editing

    monkeypatch.setattr("brain.operations.dry_run.load", loads)
    bench.connector.hook = after_the_edit
    doing = asyncio.create_task(do(bench, act, source))
    doing.add_done_callback(lambda _: loaded.set())  # a refused test loads nothing
    await held.wait(doing)
    editing = asyncio.create_task(client())
    await until_a_lock(bench.conn)
    held.release()
    status, body = await doing
    await editing
    assert (status, marks) == (200, [False]), body
    assert await marked(bench.conn, source_id) is False
    url, enabled, bound, files = await state(bench, source_id)
    assert (url, enabled, bound) == (B, name == "enable", name == "approve")  # the control
    assert files == ([own(source_id)] if name == "credential" else [])
    assert built_for(bench) == ([A] if name == "test" else [])
    if name == "test":
        assert body["report"]["passed"] is True
    else:
        assert body["source"]["settings"]["url"] == A
        assert body["source"]["unconfirmed"] is False
    if name == "approve":
        pinned = await bench.rows("SELECT config_digest FROM source_secret_bindings")
        assert pinned == [(config_digest(bench.type, config(source_id, act, A)),)]


async def test_an_edit_between_the_commit_and_the_load_stops_the_test(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was compared twice is one digest: the mark is gone, and nothing is tested for B."""
    act = ACTS["test"]
    source = await draft(bench, act)
    source_id = UUID(source["id"])

    async def edit() -> None:
        assert not await marked(bench.conn, source_id)
        await client_edit(bench.conn, source_id, config(source_id, act, B), bench.settings)

    at_the_load(monkeypatch, edit)
    status, body = await do(bench, act, source)
    assert (status, body["error"]["code"]) == (409, "changed")
    assert bench.connector.sources == []


async def test_while_the_connector_works_the_mark_is_gone(bench: Bench) -> None:
    source = await draft(bench, ACTS["test"])
    source_id = UUID(source["id"])
    marks: list[bool] = []

    async def look(_: Source) -> None:
        marks.append(await marked(bench.conn, source_id))

    bench.connector.hook = look
    before = await bench.rows(UPDATED, source_id)
    status, body = await do(bench, ACTS["test"], source)
    assert (status, body["report"]["passed"]) == (200, True)
    assert (marks, built_for(bench)) == ([False], [A])
    assert await bench.rows(UPDATED, source_id) == before  # the mark changes nothing else


@EACH
async def test_there_and_back_again_is_what_the_person_saw(bench: Bench, name: str) -> None:
    act = ACTS[name]
    source = await draft(bench, act)
    source_id = UUID(source["id"])
    for url in (B, A):
        await client_edit(bench.conn, source_id, config(source_id, act, url), bench.settings)
    assert await marked(bench.conn, source_id)
    status, body = await do(bench, act, source)
    if name != "test":  # it approves nothing; the others need the state too (M13-40)
        assert (status, body["error"]["code"]) == (409, "changed")
        assert await marked(bench.conn, source_id)
        source = await bench.detail(source)
        status, body = await do(bench, act, source)
    assert status == 200, body
    assert not await marked(bench.conn, source_id)
    assert (await state(bench, source_id))[0] == A


async def test_removed_comes_before_changed_at_the_row_that_is_loaded(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: the digest compared first."""
    act = ACTS["test"]
    source = await draft(bench, act)
    source_id = UUID(source["id"])

    async def gone() -> None:
        await client_edit(bench.conn, source_id, config(source_id, act, B), bench.settings)
        await bench.ok("DELETE", f"/{source_id}")

    at_the_load(monkeypatch, gone)
    status, body = await do(bench, act, source)
    assert (status, body["error"]["code"]) == (409, "removed")
    assert bench.connector.sources == []


# --- a page that did not show it (M13-31, decision 3) -------------------------------------------


@EACH
@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
async def test_an_act_on_settings_that_were_not_shown_as_such_is_changed(
    bench: Bench, name: str, on: bool
) -> None:
    """The digest is right, as that of a page is which is older than its server."""
    act = ACTS[name]
    source = await draft(bench, act, enabled=on)
    source_id = UUID(source["id"])
    before = await state(bench, source_id)
    without = {key: value for key, value in act.body(source).items() if key != SHOWN}
    path = f"/{source_id}{act.path}"
    for body in (without, {**without, SHOWN: False}):
        assert await bench.refused(act.method, path, body) == CHANGED
        assert await state(bench, source_id) == before
        assert await marked(bench.conn, source_id)
    assert bench.connector.sources == []
    assert await bench.rows("SELECT count(*) FROM jobs") == [(0,)]
    status, _ = await do(bench, act, source)
    assert status == 200
    assert not await marked(bench.conn, source_id)


@EACH
async def test_without_the_mark_the_key_means_nothing(bench: Bench, name: str) -> None:
    act = ACTS[name]
    for number, more in enumerate(({}, {SHOWN: False}, {SHOWN: True})):
        source_id = uuid4()
        held = config(source_id, act, A)
        await insert(
            bench.conn, f"w{number}", bench.type, held, source_id=source_id, unconfirmed=False
        )
        source = (await bench.ok("GET", f"/{source_id}"))["source"]
        body = {key: value for key, value in act.body(source).items() if key != SHOWN}
        await bench.ok(act.method, f"/{source_id}{act.path}", {**body, **more})


# --- what leaves the mark ------------------------------------------------------------------------


async def test_an_act_that_is_refused_leaves_the_mark(bench: Bench) -> None:
    """For another reason than the digest. Nothing of any table changes."""
    source_id = uuid4()
    held = {"url": A, "token_ref": own(source_id), "key_ref": "placed"}
    await insert(bench.conn, "wiki", bench.type, held, source_id=source_id)
    path = f"/{source_id}"
    source = (await bench.ok("GET", path))["source"]
    digest = shown(source)
    crons = {"schedule": None, "reconcile_schedule": None}
    settings = source["settings"]
    absent = bench.rebuilt(source_secrets_dir=bench.entered / "absent")
    nowhere = bench.rebuilt(source_secrets_dir=None)
    cases: tuple[tuple[Any, ...], ...] = (
        (bench, "POST", "/enable", {}, (409, "not_ready", None)),
        (bench, "POST", "/approve", {"references": ["other"]}, (422, "invalid", "references")),
        (bench, "PUT", "/credentials/other", {"value": "x"}, (422, "invalid", "references")),
        (nowhere, "PUT", "/credentials/token", {"value": "x"}, (409, "credential_entry_off", None)),
        (absent, "POST", "/test", {}, (409, "credential_entry_off", None)),
        (bench, "PUT", "", {**crons, "settings": {"password": "x"}}, (422, "invalid", "settings")),
        (bench, "PUT", "", {**crons, "settings": settings, "schedule": "x"}, "schedule"),
        *(
            (
                bench,
                act.method,
                act.path,
                {**act.body(source), "expected_digest": "0" * 64},
                CHANGED,
            )
            for act in ACTS.values()
            if act.ref != "console"
        ),
    )
    for one, method, rest, body, expected in cases:
        sent = {**digest, **body}
        if rest == "/test":
            sent.pop("shown_state")
        found = await one.refused(method, path + rest, sent)
        wanted = (422, "invalid", expected) if isinstance(expected, str) else expected
        assert found == wanted, (rest, body)
    assert await marked(bench.conn, source_id)
    assert bench.connector.sources == []


async def test_the_stop_a_sync_a_removal_and_reading_leave_the_mark(bench: Bench) -> None:
    source = await draft(bench, ACTS["enable"], enabled=True)
    source_id = UUID(source["id"])
    path = f"/{source_id}"
    await bench.ok("POST", f"{path}/sync", {})
    assert await marked(bench.conn, source_id)
    stopped = (await bench.ok("POST", f"{path}/disable", {}))["source"]
    assert (stopped["state"], stopped["unconfirmed"]) == ("draft", True)
    listed = (await bench.ok("GET", ""))["sources"]
    assert [each["unconfirmed"] for each in listed] == [True]
    assert await marked(bench.conn, source_id)
    assert (await bench.ok("DELETE", path))["source"]["unconfirmed"] is True
    assert await marked(bench.conn, source_id)


async def test_a_switch_that_is_on_already_confirms_too(bench: Bench) -> None:
    source = await draft(bench, ACTS["enable"], enabled=True)
    path = f"/{source['id']}/enable"
    found = (await bench.ok("POST", path, shown(source)))["source"]
    assert (found["state"], found["unconfirmed"]) == ("on", False)


@EACH
async def test_an_act_of_no_person_leaves_the_mark(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The act is done without a word about the dialog, which is a person's; ``Ask`` alone says
    that no person acts, by the door of the request. The test alone is refused: nobody but a
    person has such settings tested (``docs/work/M13-29.md`` decision 3)."""

    def nobody(*args: Any, door: str) -> Ask:
        assert door == CONSOLE
        return Ask(*args, door=MCP)

    act = ACTS[name]
    source = await draft(bench, act)
    monkeypatch.setattr(console_write_routes, "Ask", nobody)
    asked = {key: value for key, value in act.body(source).items() if key != SHOWN}
    response = await bench.send(act.method, f"/{source['id']}{act.path}", asked)
    status, body = response.status_code, response.json()
    assert await marked(bench.conn, UUID(source["id"]))
    if name == "test":
        assert (status, body["error"]["code"]) == (409, "changed")
        assert bench.connector.sources == []
        return
    assert status == 200, body
    assert body["source"]["unconfirmed"] is True


@EACH
async def test_the_mark_is_gone_for_good(bench: Bench, name: str) -> None:
    act = ACTS[name]
    source = await draft(bench, act)
    source_id = UUID(source["id"])
    status, body = await do(bench, act, source)
    assert status == 200, body
    assert not await marked(bench.conn, source_id)
    await bench.ok("POST", f"/{source_id}/disable", {})
    await onboard_stop.unbind(bench.conn, source_id)
    await client_edit(bench.conn, source_id, {"url": B}, bench.settings)
    assert not await marked(bench.conn, source_id)


async def test_a_write_of_the_catalog_leaves_the_mark(bench: Bench) -> None:
    """``sources.upsert`` of a row that is there (mutation: the conflict branch that sets it)."""
    source_id = await insert(bench.conn, "wiki", bench.type, {"url": A})
    written = await sources.upsert(
        bench.conn, name="wiki", connector_type=bench.type, config={"url": B}
    )
    assert (written.id, written.unconfirmed) == (source_id, True)
    await client_edit(bench.conn, source_id, {"url": A}, bench.settings, schedule="0 * * * *")
    assert await marked(bench.conn, source_id)
    new = await sources.upsert(bench.conn, name="new", connector_type=bench.type)
    assert new.unconfirmed is False


async def test_a_source_is_confirmed_only_inside_a_transaction(bench: Bench) -> None:
    source_id = await insert(bench.conn, "wiki", bench.type, {})
    with pytest.raises(CatalogError):
        await source_confirmation.confirm(bench.conn, source_id)
    assert await marked(bench.conn, source_id)
    before = await bench.rows(UPDATED, source_id)
    for expected in (True, False):
        async with bench.conn.transaction():
            assert await source_confirmation.confirm(bench.conn, source_id) is expected
    assert await bench.rows(UPDATED, source_id) == before


@pytest.mark.parametrize(
    "asked",
    [Ask, onboard.add, onboard.update, onboard.bind, onboard.enable, confirmed, reviewed],
)
def test_whether_a_person_acts_has_no_default(asked: Callable[..., Any]) -> None:
    """So no caller forgets it: a client would confirm its own settings."""
    person = inspect.signature(asked).parameters["door" if asked is Ask else "person"]
    assert person.kind is inspect.Parameter.KEYWORD_ONLY
    assert person.default is inspect.Parameter.empty
