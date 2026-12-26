"""``GET /api/sources`` field by field (M13-5 criteria 3, 4 and 5). Real PostgreSQL and a real
directory, synthetic data."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core.secret_refs import Secret
from brain.core.source_secrets import held, store
from brain.operations.console_settings_policy import settings_digest, source_state
from tests.operations.console_support import (
    Console,
    add,
    approve,
    build_console,
    configure,
    directories,
    own,
)
from tests.operations.support import NOW, AConn, Clock, operator, run, settings

pytestmark = pytest.mark.anyio

T = "2026-06-01T{}Z"
NO_RUNS: dict[str, Any] = {
    "last_sync": None,
    "last_reconcile": None,
    "last_sync_success_at": None,
    "last_reconcile_success_at": None,
}


def ago(**kw: float) -> datetime:
    return NOW - timedelta(**kw)


def shown_run(kind: str, status: str, started: str, finished: str | None, error: str | None) -> Any:
    return {
        "kind": kind,
        "status": status,
        "started_at": T.format(started),
        "finished_at": None if finished is None else T.format(finished),
        "error_class": error,
    }


async def seed(conn: AConn, changes: dict[str, Any]) -> list[dict[str, Any]]:
    """One source per state, binding state and last-run case, and the exact JSON of each."""
    expected: list[dict[str, Any]] = []

    def expect(source_id: UUID, name: str, state: str, credential: str, **more: Any) -> None:
        expected.append(
            {
                "id": str(source_id),
                "name": name,
                "connector_type": "web",
                "state": state,
                "removed_at": None,
                "schedule": None,
                "reconcile_schedule": None,
                "next_sync_at": None,
                "next_reconcile_at": None,
                "credential_state": credential,
                "unconfirmed": False,
                **NO_RUNS,
                **more,
            }
        )

    fraction = timedelta(microseconds=250_000)
    plain = await add(conn, "on", schedule="*/15 * * * *", reconcile_schedule="0 2 * * *")
    await run(conn, plain, "backfill", "succeeded", ago(hours=3), ago(hours=2) + fraction)
    await run(
        conn,
        plain,
        "incremental",
        "failed",
        ago(hours=1),
        ago(minutes=59),
        counts={"error_class": "PermissionError", "added": 3},
    )
    await run(conn, plain, "reconcile", "succeeded", ago(minutes=30), ago(minutes=29))
    expect(
        plain,
        "on",
        "on",
        "not_needed",
        schedule="*/15 * * * *",
        reconcile_schedule="0 2 * * *",
        next_sync_at=T.format("12:15:00.000000"),
        next_reconcile_at="2026-06-02T02:00:00.000000Z",
        last_sync=shown_run(
            "incremental", "failed", "11:00:00.000000", "11:01:00.000000", "PermissionError"
        ),
        last_reconcile=shown_run(
            "reconcile", "succeeded", "11:30:00.000000", "11:31:00.000000", None
        ),
        last_sync_success_at=T.format("10:00:00.250000"),
        last_reconcile_success_at=T.format("11:31:00.000000"),
    )

    bad = await add(conn, "bad schedule", schedule="every hour", reconcile_schedule="0 2 * * *")
    expect(
        bad,
        "bad schedule",
        "on",
        "not_needed",
        schedule="every hour",
        reconcile_schedule="0 2 * * *",
        next_reconcile_at="2026-06-02T02:00:00.000000Z",
    )

    draft = await add(conn, "draft", enabled=False, schedule="* * * * *")
    expect(draft, "draft", "draft", "not_needed", schedule="* * * * *")

    off = await add(conn, "off", enabled=False, schedule="* * * * *")
    await run(conn, off, "backfill", "running", ago(minutes=2))
    await run(conn, off, "reconcile", "failed", ago(minutes=2), counts={"error_class": "bad name"})
    expect(
        off,
        "off",
        "off",
        "not_needed",
        schedule="* * * * *",
        last_sync=shown_run("backfill", "running", "11:58:00.000000", None, None),
        last_reconcile=shown_run(
            "reconcile", "failed", "11:58:00.000000", "11:59:00.000000", "Exception"
        ),
    )

    removed = await add(conn, "removed", schedule="* * * * *", removed_at=ago(days=1))
    expect(
        removed,
        "removed",
        "removed",
        "outdated",  # its settings are not read for the list (M13-28 decision 6)
        schedule="* * * * *",
        removed_at="2026-05-31T12:00:00.000000Z",
    )

    on_disk = settings(**changes)
    for state, stored, bound, changed in (
        ("missing", False, True, False),
        ("outdated", True, True, True),
        ("unapproved", True, False, False),
        ("ready", True, True, False),
    ):
        name = f"credential {state}"
        source_id = await add(conn, name, enabled=False)
        config = {"token_ref": own(source_id), "in": [{"key_ref": "a_placed_file"}]}
        await configure(conn, source_id, config)
        if stored:
            store(on_disk, source_id, "token", Secret("synthetic-value"))
        if bound:
            await approve(conn, source_id, own(source_id), "a_placed_file")
        if changed:
            await configure(conn, source_id, {**config, "base_url": "https://example.invalid"})
        expect(source_id, name, "draft", state)

    partial = await add(conn, "credential partial", enabled=False)
    config = {"token_ref": "a_placed_file", "key_ref": "another_placed_file"}
    await configure(conn, partial, config)
    await approve(conn, partial, "a_placed_file")
    expect(partial, "credential partial", "draft", "unapproved")
    cursor = await conn.execute(
        "SELECT id, connector_type, config, schedule, reconcile_schedule FROM sources"
    )
    digests: dict[str, str | None] = {
        str(row[0]): settings_digest(*row[1:]) for row in await cursor.fetchall()
    }
    # An approval counts only while it covers the settings, whatever it leaves out of them.
    covers = {
        "credential outdated": False,
        **dict.fromkeys([f"credential {each}" for each in ("missing", "ready", "partial")], True),
    }
    cursor = await conn.execute(
        "SELECT id, name, updated_at, bound_at FROM sources LEFT JOIN source_secret_bindings "
        "ON source_id = id"
    )
    states: dict[str, str | None] = {}
    there = held(on_disk, [UUID(each) for each in digests])
    for source_id, name, updated, bound_at in await cursor.fetchall():
        assert (bound_at is not None) is (name in covers), name
        at = bound_at if covers.get(name) else None
        states[str(source_id)] = source_state(source_id, updated, at, there[source_id].times)
    digests[str(removed)] = states[str(removed)] = None
    return [
        {**each, "settings_digest": digests[each["id"]], "source_state": states[each["id"]]}
        for each in expected
    ]


async def test_every_case_gives_exactly_the_expected_json(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    expected = await seed(aconn, changes)
    found = await build_console(db_url, **changes).list()
    assert found == {
        "now": T.format("12:00:00.000000"),
        "credential_entry": True,
        "connector_types": ["files", "web"],
        "sources": sorted(expected, key=lambda each: each["name"]),
    }


async def test_names_are_in_code_point_order_whatever_the_collation(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    await aconn.execute('ALTER TABLE sources ALTER COLUMN name TYPE text COLLATE "und-x-icu"')
    names = ["b", "B", "a", "A", "é", "z", "Z", "_x", "ä", "密钥", "😀", "\uff21"]
    for name in names:
        await add(aconn, name)
    rows = await (await aconn.execute("SELECT name FROM sources ORDER BY name")).fetchall()
    assert [row[0] for row in rows] != sorted(names)  # the control: the database orders otherwise
    found = await build_console(db_url).list()
    assert [each["name"] for each in found["sources"]] == sorted(names)


async def test_an_empty_catalog_and_the_types(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    console = build_console(db_url, connector_types=["web", "files", "a-type", "web"])
    found = await console.list()
    assert found["sources"] == []
    assert found["connector_types"] == ["a-type", "files", "web"]
    assert (await build_console(db_url, connector_types=()).list())["connector_types"] == []


async def test_now_is_one_reading_of_the_clock_made_after_the_check(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic", schedule="* * * * *", reconcile_schedule="* * * * *")
    readings: list[datetime] = []
    console = build_console(db_url)

    class Ticking(Clock):
        def __call__(self) -> datetime:
            readings.append(NOW + timedelta(minutes=len(readings)))
            return readings[-1]

    ticking = build_console(db_url, clock=Ticking(), fake=console.fake)
    assert (await ticking.list())["now"] == T.format("12:00:00.000000")
    detail = await ticking.detail(source_id)
    assert detail["now"] == T.format("12:01:00.000000")
    assert detail["source"]["next_sync_at"] == T.format("12:02:00.000000")
    assert len(readings) == 2
    assert (await ticking.get("/api/sources", console.token("user"))).status_code == 403
    assert len(readings) == 2


# --- criterion 5: the credential state, end to end ------------------------------------------------


async def state_of(console: Console, source_id: UUID) -> str:
    detail = (await console.detail(source_id))["source"]
    listed = {each["id"]: each for each in (await console.list())["sources"]}[str(source_id)]
    assert listed == {key: detail[key] for key in listed}  # the list and the detail agree
    return str(detail["credential_state"])


async def test_a_platform_secret_s_name_is_never_ready(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    config = {"token_ref": "database_password", "key_ref": "a_placed_file"}
    source_id = await add(aconn, "synthetic", config=config)
    console = build_console(db_url)
    assert await state_of(console, source_id) == "unapproved"
    await approve(aconn, source_id, "a_placed_file")
    assert await state_of(console, source_id) == "unapproved"
    # A binding row that something else wrote with the platform name in it changes nothing.
    await aconn.execute(
        "UPDATE source_secret_bindings SET secret_names = '{a_placed_file,database_password}'"
    )
    assert await state_of(console, source_id) == "unapproved"
    # Outdated comes first: the page asks for a new approval, which then stays `unapproved`.
    await configure(aconn, source_id, {**config, "base_url": "https://example.invalid"})
    assert await state_of(console, source_id) == "outdated"


async def test_the_embeddings_credential_is_a_platform_secret_here_too(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic", config={"token_ref": "embeddings_key"})
    await approve(aconn, source_id, "embeddings_key")
    assert await state_of(build_console(db_url), source_id) == "ready"
    console = build_console(db_url, embeddings_credential_ref="embeddings_key")
    assert await state_of(console, source_id) == "unapproved"


async def test_a_change_of_a_file_or_an_approval_moves_the_state_and_no_digest(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    """Criterion 7, last part, with criterion 5."""
    await operator(aconn)
    changes = directories(tmp_path)
    source_id = await add(aconn, "synthetic")
    await configure(aconn, source_id, {"token_ref": own(source_id)})
    console = build_console(db_url, **changes)
    digests = set()

    async def look() -> str:
        digests.add((await console.detail(source_id))["source"]["settings_digest"])
        return await state_of(console, source_id)

    assert await look() == "missing"
    store(settings(**changes), source_id, "token", Secret("synthetic-value"))
    assert await look() == "unapproved"
    await approve(aconn, source_id, own(source_id))
    assert await look() == "ready"
    store(settings(**changes), source_id, "token", Secret("synthetic-other"))
    assert await look() == "ready"
    assert len(digests) == 1


async def test_a_binding_state_this_code_does_not_know_is_unapproved(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic", config={"token_ref": "a_placed_file"})
    monkeypatch.setattr(
        "brain.core.catalog.source_overview.binding_state", lambda *args, **kwargs: "of tomorrow"
    )
    assert await state_of(build_console(db_url), source_id) == "unapproved"
