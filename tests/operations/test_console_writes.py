"""Adding, changing, approving and switching a source through the console (M13-6 criteria 5, 6, 9,
10, 16). Real PostgreSQL and a real directory; every answer passes the contract check."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import source_overview
from brain.core.catalog.assets import Change, apply_change
from brain.core.catalog.source_removal import remove
from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES, config_digest
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations import console_reads, onboard, onboard_source
from brain.operations.console_reads import CredentialDirectory
from tests.operations.console_support import ActiveConnections, Before, BlockedListing
from tests.operations.console_write_support import ENTERED, VALUE, Bench, posted, stated
from tests.operations.onboard_support import Desk

pytestmark = pytest.mark.anyio
A = {**ENTERED, "url": "https://a.invalid"}
B = {**ENTERED, "url": "https://b.invalid"}


async def stored(bench: Bench) -> list[tuple[Any, ...]]:
    return await bench.rows("SELECT name, config, enabled FROM sources ORDER BY name")


# --- criterion 16: the page's own sequence --------------------------------------------------------


async def test_the_pages_sequence_with_values_from_its_answers_only(bench: Bench) -> None:
    bench.backend.add("one", "docs/one.txt", b"text", principals=["public"])
    source = await bench.add("wiki", A, schedule="0 * * * *")
    assert (source["state"], source["credential_state"]) == ("draft", "missing")
    source = await bench.store(source)
    (reference,) = source["references"]
    assert (reference["name"], reference["stored"]) == ("console:token", True)
    assert source["credential_state"] == "unapproved"
    source = await bench.approve(source, *[each["name"] for each in source["references"]])
    assert source["credential_state"] == "ready"
    report = (await bench.post(source, "test"))["report"]
    assert (report["passed"], report["sampled"]) == (True, 1)
    source = (await bench.post(source, "enable"))["source"]
    assert source["state"] == "on"
    assert source["next_sync_at"] is not None
    assert (await bench.post(source, "sync"))["queued"] is True
    source = (await bench.post(source, "disable"))["source"]
    assert source["state"] == "draft"  # off, and no run yet
    source = (await bench.ok("DELETE", f"/{source['id']}"))["source"]
    assert (source["state"], source["credentials_left"]) == ("removed", False)
    assert bench.files() == []


# --- criterion 5: add -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "names"),
    [
        ({"url": "https://a.invalid", "n": [1, None, 2.5]}, {}),
        ({"token_ref": "placed_token"}, {}),
        (ENTERED, {("token_ref",): "token"}),
        (
            {"a_ref": "console:a", "in": [{"b_ref": "console:b"}], "c_ref": "placed"},
            {("a_ref",): "a", ("in", 0, "b_ref"): "b"},
        ),
    ],
)
async def test_a_new_source_is_stored_once_and_off(
    bench: Bench, config: dict[str, Any], names: dict[tuple[Any, ...], str]
) -> None:
    source = await bench.add("wiki", config, schedule="0 * * * *", reconcile_schedule="0 2 * * *")
    assert source["settings"] == config
    ((name, held, enabled),) = await stored(bench)
    assert (name, enabled) == ("wiki", False)
    for path, field in names.items():
        *parents, key = path
        place: Any = held
        for part in parents:
            place = place[part]
        assert place[key] == source_secret_name(UUID(source["id"]), field)
        place[key] = f"console:{field}"
    assert held == config
    assert (source["schedule"], source["reconcile_schedule"]) == ("0 * * * *", "0 2 * * *")


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"name": "  "}, "name"),
        ({"name": "x" * 3000}, "name"),
        ({"name": "nul\0"}, "name"),
        ({"connector_type": "absent"}, "connector_type"),
        ({"schedule": "every day"}, "schedule"),
        ({"reconcile_schedule": "61 * * * *"}, "reconcile_schedule"),
        ({"settings": {"password": "x"}}, "settings"),
        ({"settings": {"token_ref": None}}, "settings"),
        ({"settings": {**ENTERED, "password": "x"}}, "settings"),  # refused by the second step
        ({"settings": {**ENTERED, "a_ref": "database_password"}}, "settings"),
        ({"settings": {**ENTERED, "a_ref": "console:Bad"}}, "settings"),
        ({"settings": {"a_ref": "ui.x"}}, "settings"),
        ({"settings": {"url": "https://user:pw@a.invalid/x"}}, "settings"),
        ({"settings": {"in": [{"url": "https://user@a.invalid"}]}}, "settings"),
        ({"settings": {"n": 2**70}}, "settings"),
    ],
)
async def test_a_refused_source_leaves_no_row_and_no_taken_name(
    bench: Bench, change: dict[str, Any], field: str
) -> None:
    body = {**bench.definition("wiki", {}), **change}
    assert await bench.refused("POST", "", body) == (422, "invalid", field)
    assert await stored(bench) == []
    await bench.add("wiki", ENTERED)


@pytest.mark.parametrize("name", sorted({*PLATFORM_SECRET_NAMES, "embed_token"}))
async def test_a_platform_secret_is_refused(bench: Bench, name: str) -> None:
    bench = bench.rebuilt(embeddings_credential_ref="embed_token")
    for config in ({"token_ref": name}, {**ENTERED, "in": [{"a_ref": name}]}):
        found = await bench.refused("POST", "", bench.definition("wiki", config))
        assert found == (422, "invalid", "settings")
    source = await bench.add("wiki", ENTERED)
    body = bench.edit(source, {"token_ref": name})
    assert await bench.refused("PUT", f"/{source['id']}", body) == (422, "invalid", "settings")
    body = {**stated(source), "references": [name]}
    found = await bench.refused("POST", f"/{source['id']}/approve", body)
    assert found == (422, "invalid", "references")


async def test_the_name_of_a_live_and_of_a_removed_source_is_taken(bench: Bench) -> None:
    await bench.add("live", {"a": 1})
    gone = await bench.add("gone", {"a": 1})
    await bench.ok("DELETE", f"/{gone['id']}")
    for name in ("live", "gone"):
        for config in ({"a": 2}, ENTERED):
            found = await bench.refused("POST", "", bench.definition(name, config))
            assert found == (409, "name_taken", "name")


async def test_two_requests_for_one_name_give_one_source(bench: Bench) -> None:
    sent = [bench.send("POST", "", bench.definition("wiki", {"n": n})) for n in range(2)]
    answers = await asyncio.gather(*sent)
    assert sorted(each.status_code for each in answers) == [201, 409]
    assert len(await stored(bench)) == 1


async def test_the_command_refuses_an_address_with_a_credential_too(desk: Desk) -> None:
    for address in ("https://user:pw@a.invalid", "\tsmb://user@a.invalid/share"):
        text = await desk.refused("add", desk.file("wiki", {"in": [{"url": address}]}))
        assert "`config.in[0].url` is an address that holds a user name or a password" in text
        assert "user:" not in text
    await desk.ok("add", desk.file("wiki", {"url": "https://a.invalid/x@y?z=a@b", "m": "a@b.c"}))


# --- criterion 6: edit ----------------------------------------------------------------------------


async def test_a_new_schedule_keeps_the_approval_and_new_settings_void_it(bench: Bench) -> None:
    source = await bench.ready("wiki", A, on=True)
    source = await bench.edited(source, A, schedule="5 * * * *")
    assert (source["schedule"], source["credential_state"]) == ("5 * * * *", "ready")
    changed = await bench.edited(source, B)
    assert (changed["state"], changed["credential_state"]) == ("on", "outdated")
    assert await bench.job_reads(source) is None
    back = await bench.edited(changed, A)  # nothing the approval was for has changed
    assert (back["credential_state"], back["settings_digest"]) == (
        "ready",
        source["settings_digest"],
    )
    assert await bench.job_reads(source) == VALUE


async def test_a_stale_digest_changes_nothing(bench: Bench) -> None:
    first = await bench.add("wiki", A)
    row = await bench.rows("SELECT config FROM sources")
    pinned = config_digest(bench.type, row[0][0])
    path = f"/{first['id']}"
    now = first
    for change in (
        {"config": B},
        {"config": B, "schedule": "1 * * * *"},
        {"config": B, "schedule": "1 * * * *", "reconcile_schedule": "2 * * * *"},
    ):
        before, now = now, await bench.edited(now, change.pop("config"), **change)
        found = await bench.refused("PUT", path, bench.edit(before, A))
        assert found == (409, "changed", None)
    for digest in (pinned, "", "x" * 64):
        body = bench.edit(now, A, expected_digest=digest)
        assert await bench.refused("PUT", path, body) == (409, "changed", None)
        # The digest comes before everything that the settings are refused for.
        body = bench.edit(now, {"password": "x"}, expected_digest=digest, schedule="bad")
        assert await bench.refused("PUT", path, body) == (409, "changed", None)
    gone = await bench.add("gone", {})
    await bench.ok("DELETE", f"/{gone['id']}")
    body = bench.edit(gone, A, expected_digest="x")
    assert await bench.refused("PUT", f"/{gone['id']}", body) == (409, "removed", None)


async def test_an_edit_that_waited_for_another_is_refused(bench: Bench) -> None:
    """Mutation: a digest compared before the lock is taken passes here."""
    source = await bench.add("wiki", A)
    other = await bench.connection()
    async with other, other.transaction():
        await onboard_source.locked(other, UUID(source["id"]))
        waiting = asyncio.create_task(
            bench.send("PUT", f"/{source['id']}", bench.edit(source, {"a": 2}))
        )
        await waits_for_a_lock(bench)
        await other.execute("UPDATE sources SET config = '{\"a\": 1}'")
    assert (await waiting).json()["error"]["code"] == "changed"
    assert (await stored(bench))[0][1] == {"a": 1}


async def waits_for_a_lock(bench: Bench) -> None:
    async with asyncio.timeout(15):
        query = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
        while (await bench.rows(query))[0][0] == 0:
            await asyncio.sleep(0.01)


async def test_two_edits_with_one_digest_give_one_change(bench: Bench) -> None:
    source = await bench.add("wiki", A)
    sent = [
        bench.send("PUT", f"/{source['id']}", bench.edit(source, {**B, "n": n})) for n in (1, 2)
    ]
    answers = await asyncio.gather(*sent)
    assert sorted(each.status_code for each in answers) == [200, 409]


async def test_an_unknown_source_is_not_found_by_any_request(bench: Bench) -> None:
    path = "/00000000-0000-4000-8000-000000000000"
    digest = {"expected_digest": "x"}
    for method, rest, body in (
        ("PUT", "", {**digest, "schedule": None, "reconcile_schedule": None, "settings": {}}),
        ("PUT", "/credentials/token", {**digest, "value": "x"}),
        ("POST", "/approve", {**digest, "references": ["x"]}),
        *(("POST", f"/{action}", digest) for action in ("test", "enable")),
        *(("POST", f"/{action}", {}) for action in ("disable", "sync")),
        ("DELETE", "", None),
    ):
        assert await bench.refused(method, path + rest, body) == (404, "not_found", None)


# --- criterion 9: approve -------------------------------------------------------------------------


async def test_exactly_the_given_names_are_approved(bench: Bench) -> None:
    config = {"a_ref": "console:a", "b_ref": "placed_b", "url": "https://a.invalid"}
    source = await bench.store(await bench.add("wiki", config), field="a")
    part = await bench.approve(source, "console:a")
    assert part["credential_state"] == "unapproved"
    names = "SELECT secret_names, config_digest FROM source_secret_bindings"
    held = (await bench.rows("SELECT config FROM sources"))[0][0]
    pinned = config_digest(bench.type, held)
    assert await bench.rows(names) == [([held["a_ref"]], pinned)]
    whole = await bench.approve(part, "placed_b", "console:a")
    assert whole["credential_state"] == "ready"
    ((bound, digest),) = await bench.rows(names)
    assert (sorted(bound), digest) == (sorted([held["a_ref"], "placed_b"]), pinned)


async def test_a_refused_approval_binds_nothing(bench: Bench) -> None:
    source = await bench.add("wiki", {**ENTERED, "a_ref": "placed"})
    path = f"/{source['id']}/approve"
    own = source_secret_name(UUID(source["id"]), "token")
    for names in (
        [],
        ["placed", "placed"],
        ["console:token", "console:token"],
        [f"n{n}" for n in range(65)],
        ["other"],
        ["console:other"],
        ["database_password"],
        [own],
        ["ui.x"],
        ["console:Bad"],
        ["console:"],
        ["not a name"],
        ["placed", 7],
        "placed",
        None,
    ):
        body = {**stated(source), "references": names}
        assert await bench.refused("POST", path, body) == (422, "invalid", "references"), names
    body = {**stated(source), "expected_digest": "x", "references": ["placed"]}
    assert await bench.refused("POST", path, body) == (409, "changed", None)


async def test_an_approval_waits_for_a_command_and_not_for_a_sync(bench: Bench) -> None:
    source = await bench.add("wiki", {"token_ref": "placed"})
    source_id = UUID(source["id"])
    held = (await bench.rows("SELECT config FROM sources"))[0][0]
    other = await bench.connection()
    async with other:
        async with other.transaction():
            await onboard.bind(
                other,
                source_id,
                ["placed"],
                expected_digest=config_digest(bench.type, held),
                expected_state=None,
                look=CredentialDirectory(bench.settings).look,
                settings=bench.settings,
                person=True,
            )
            body = {**stated(source), "references": ["placed"]}
            path = f"/{source['id']}/approve"
            waiting = asyncio.create_task(bench.send("POST", path, body))
            await waits_for_a_lock(bench)
        # It saw the source before that approval (docs/work/M13-40.md decision 1).
        answer = await waiting
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "changed")
        # Mutation: with FOR UPDATE in `bind` this waits for the batch and is a 503.
        short = bench.rebuilt(operator_timeout_seconds=1)
        source = await bench.detail(source)
        async with other.transaction():
            await apply_change(other, Change(source_id, "one", "added", "k", path="a.md"))
            assert (await short.approve(source))["credential_state"] == "ready"


# --- criterion 10: the switch ---------------------------------------------------------------------


async def updated(bench: Bench) -> Any:
    return await bench.rows("SELECT id, enabled, updated_at FROM sources ORDER BY id")


async def test_only_a_ready_source_is_switched_on_and_repeating_is_no_error(bench: Bench) -> None:
    plain = await bench.add("plain", {})
    assert (await bench.post(plain, "enable"))["source"]["state"] == "on"
    source = await bench.add("wiki", A)
    path = f"/{source['id']}/enable"
    refused = (409, "not_ready", None)
    assert await bench.refused("POST", path, stated(source)) == refused  # missing
    source = await bench.store(source)
    assert await bench.refused("POST", path, stated(source)) == refused  # unapproved
    source = await bench.edited(await bench.approve(source), B)
    assert await bench.refused("POST", path, stated(source)) == refused  # outdated
    source = await bench.approve(source)
    bench.file(source).unlink()
    source = await bench.detail(source)
    assert (
        await bench.refused("POST", path, stated(source)) == refused
    )  # approved, and the file is gone
    source = await bench.store(source)
    source = (await bench.post(source, "enable"))["source"]
    assert source["state"] == "on"
    before = await updated(bench)
    await bench.post(source, "enable")
    assert await updated(bench) == before
    changed = await bench.edited(source, A)
    before = await updated(bench)
    found = (await bench.post(changed, "enable"))["source"]  # on and outdated: still on
    assert (found["state"], found["credential_state"]) == ("on", "outdated")
    assert await updated(bench) == before
    changed = (await bench.post(changed, "disable"))["source"]
    before = await updated(bench)
    assert (await bench.post(changed, "disable"))["source"]["state"] == "draft"
    assert await updated(bench) == before
    assert await bench.refused("POST", path, stated(changed)) == refused


async def test_a_placed_name_needs_no_directory(bench: Bench) -> None:
    source = await bench.add("wiki", {"token_ref": "placed"})
    path = f"/{source['id']}/enable"
    assert await bench.refused("POST", path, stated(source)) == (409, "not_ready", None)
    source = await bench.approve(source)
    unset = bench.rebuilt(source_secrets_dir=None)
    assert (await unset.post(source, "enable"))["source"]["state"] == "on"


async def test_a_hung_directory_never_stops_the_switch(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The directory's time is not that of the transactions: a short time-out and a long wait for
    the directory give an answer, never a 503. Who was shown what is stored is told that it has
    changed; who was shown that nobody can tell goes on, where no credential is needed."""
    plain = await bench.add("plain", {"url": "https://a.invalid"})
    source = await bench.ready("wiki", A)
    other = await bench.ready("other", A, on=True)
    short = bench.rebuilt(operator_timeout_seconds=1)
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 1.5)
    monkeypatch.setattr(console_reads, "locked_timeout_seconds", 0.1)
    blocked = BlockedListing(monkeypatch)
    try:
        path = f"/{source['id']}/enable"
        for shown, code in ((source, "changed"), (await short.detail(source), "not_ready")):
            response = await short.send("POST", path, stated(shown))
            assert response.json()["error"]["code"] == code
        plain = await short.detail(plain)
        assert (await short.post(plain, "enable"))["source"]["state"] == "on"
        assert (await short.post(other, "disable"))["source"]["state"] == "draft"
    finally:
        blocked.release()


async def test_switching_off_never_depends_on_the_settings(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    await bench.post(source, "enable")
    await bench.rows(
        'UPDATE sources SET config = \'{"password": "x", "a_ref": 7}\', connector_type = \'gone\''
    )
    assert (await bench.post(source, "disable"))["source"]["state"] == "draft"
    assert (await stored(bench))[0][2] is False


@pytest.mark.parametrize("action", ["disable", "remove"])
async def test_the_emergency_stop_holds_when_the_answer_cannot_be_read(
    bench: Bench, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", A, on=True)

    async def fails(*_: Any, **__: Any) -> Any:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(source_overview, "overview", fails)
    if action == "remove":
        response = await bench.send("DELETE", f"/{source['id']}")
        assert bench.files() == []
    else:
        response = await bench.send("POST", f"/{source['id']}/disable", {})
    assert response.status_code == 503
    ((enabled, gone),) = await bench.rows(
        "SELECT enabled, removed_at IS NOT NULL FROM sources WHERE name = 'wiki'"
    )
    assert (enabled, gone) == (False, action == "remove")


async def test_a_switch_on_never_meets_settings_it_did_not_judge(bench: Bench) -> None:
    """The settings change between the first read and the transaction, and while it waits."""
    source = await bench.ready("wiki", A)
    raced = dict(source)

    async def change() -> None:
        raced.update(await bench.edited(raced, B))

    connections = ActiveConnections(
        bench.url, wrap=lambda conn: Before(conn, "FOR NO KEY UPDATE", change)
    )
    racing = bench.rebuilt(connections=connections)
    response = await racing.send("POST", f"/{source['id']}/enable", stated(source))
    assert response.json()["error"]["code"] == "changed"
    assert (await stored(bench))[0][2] is False
    raced = await bench.approve(raced)
    other = await bench.connection()
    async with other, other.transaction():
        await onboard_source.locked(other, UUID(source["id"]))
        waiting = asyncio.create_task(bench.send("POST", f"/{source['id']}/enable", stated(raced)))
        await waits_for_a_lock(bench)
        await other.execute("UPDATE sources SET config = config || '{\"n\": 1}'")
    assert (await waiting).json()["error"]["code"] == "changed"
    assert (await stored(bench))[0][2] is False


async def test_nothing_of_a_removed_source_can_be_changed(bench: Bench) -> None:
    source = await bench.ready("wiki", A)
    await remove(bench.conn, UUID(source["id"]))
    path, digest = f"/{source['id']}", stated(source)
    for method, rest, body in (
        ("PUT", "", bench.edit(source, B)),
        ("PUT", "/credentials/token", {**digest, "value": "other"}),
        ("POST", "/approve", {**digest, "references": ["console:token"]}),
        *(
            ("POST", f"/{action}", posted(source, action))
            for action in ("test", "enable", "disable", "sync")
        ),
    ):
        assert await bench.refused(method, path + rest, body) == (409, "removed", None), rest
    assert bench.file(source).read_text() == VALUE
