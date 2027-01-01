"""``GET /api/sources/{id}`` (M13-5 criteria 6, 8 and 10). Real PostgreSQL and a real directory,
synthetic data."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.secret_refs import Secret
from brain.core.source_secret_names_policy import temporary_name
from brain.core.source_secrets import store
from brain.operations.console_settings_policy import settings_digest, source_state
from tests.operations.console_support import (
    LIST,
    NOT_FOUND_BODY,
    UNKNOWN,
    add,
    approve,
    build_console,
    configure,
    directories,
    own,
)
from tests.operations.support import NOW, AConn, operator, raw, run, settings

pytestmark = pytest.mark.anyio


async def test_the_whole_answer(db_url: str, aconn: AConn, tmp_path: Path) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    source_id = await add(aconn, "synthetic", schedule="0 * * * *")
    config = {"base_url": "https://example.invalid", "token_ref": own(source_id), "n": [1, 2.5]}
    await configure(aconn, source_id, config)
    store(settings(**changes), source_id, "token", Secret("synthetic-value"))
    await approve(aconn, source_id, own(source_id))
    await run(aconn, source_id, "backfill", "succeeded", NOW - timedelta(hours=1))
    cursor = await aconn.execute(
        "SELECT updated_at, bound_at FROM sources JOIN source_secret_bindings ON source_id = id"
    )
    [(updated, bound)] = await cursor.fetchall()
    file = 1_780_300_800 * 10**9 + 123_456_789
    os.utime(changes["source_secrets_dir"] / own(source_id), ns=(file, file))
    shown = {
        "kind": "backfill",
        "status": "succeeded",
        "started_at": "2026-06-01T11:00:00.000000Z",
        "finished_at": "2026-06-01T11:01:00.000000Z",
        "error_class": None,
    }
    assert await build_console(db_url, **changes).detail(source_id) == {
        "now": "2026-06-01T12:00:00.000000Z",
        "credential_entry": True,
        "source": {
            "id": str(source_id),
            "name": "synthetic",
            "connector_type": "web",
            "state": "on",
            "removed_at": None,
            "schedule": "0 * * * *",
            "reconcile_schedule": None,
            "next_sync_at": "2026-06-01T13:00:00.000000Z",
            "next_reconcile_at": None,
            "credential_state": "ready",
            "last_sync": shown,
            "last_reconcile": None,
            "last_sync_success_at": shown["finished_at"],
            "last_reconcile_success_at": None,
            "settings": {**config, "token_ref": "console:token"},
            "settings_digest": settings_digest("web", config, "0 * * * *", None),
            "source_state": source_state(source_id, updated, bound, {"token": file}),
            "unconfirmed": False,
            "references": [
                {
                    "name": "console:token",
                    "stored": True,
                    "stored_at": "2026-06-01T08:00:00.123456Z",
                }
            ],
            "approved_names": ["console:token"],
            "review": {
                "addresses": [
                    {
                        "use": "read",
                        "understood": False,
                        **dict.fromkeys(("scheme", "host", "port", "path")),
                        "subdomains": False,
                        "written": "",
                        "written_cut": False,
                        "where": "settings.seeds",
                        "count": 1,
                    }
                ],
                "more": 0,
                "access": [{"code": "all_public", "where": None}],
                "credentials": [{"name": "console:token", "use": "own", "used_by": [], "more": 0}],
                "credentials_more": 0,
            },
            "credentials_left": False,
            "runs": [shown],
            "runs_limit": 50,
        },
    }


# --- criterion 6: names, in a row that SQL wrote --------------------------------------------------


async def test_no_stored_name_other_id_or_pasted_value_is_shown(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    other = uuid4()
    source_id = await add(aconn, "synthetic")
    config = {
        "token_ref": own(source_id),
        "deep": {"list": [{"key_ref": own(source_id, "key")}, {"key_ref": own(other)}]},
        "bad_ref": f"ui.{other.hex}",
        "pasted_ref": "pasted canary value",
        "inside_ref": {"value": "nested canary value", "inner_ref": "a_file"},
        "password": "refused-key-canary",
        "ui": "ui.free text",
        "note": "console:free text",
    }
    await configure(aconn, source_id, config)
    response = await build_console(db_url).get(f"{LIST}/{source_id}")
    source = response.json()["source"]
    assert source["settings"] == {
        "token_ref": "console:token",
        "deep": {"list": [{"key_ref": "console:key"}, {"key_ref": "console:(not usable)"}]},
        "bad_ref": "console:(not usable)",
        "pasted_ref": None,
        "inside_ref": {"value": None, "inner_ref": "a_file"},
        "password": None,
        "ui": "ui.free text",
        "note": "console:free text",
    }
    assert source["references"] == [
        {"name": "a_file", "stored": None, "stored_at": None},
        {"name": "console:(not usable)", "stored": None, "stored_at": None},
        {"name": "console:key", "stored": False, "stored_at": None},
        {"name": "console:token", "stored": False, "stored_at": None},
    ]
    assert source["credential_state"] == "missing"
    assert other.hex not in response.text
    assert source_id.hex not in response.text
    assert "canary" not in response.text


@pytest.mark.parametrize(
    ("config", "state"),
    [
        ({"auth_ref": {"token_ref": "a_file"}}, "unapproved"),  # a name below a *_ref object
        ({"list_ref": ["a_file"]}, "not_needed"),  # text in a list is no reference
        ({"token_ref": "no name!"}, "not_needed"),
        ({"token_ref": 7}, "not_needed"),
    ],
)
async def test_an_odd_row_never_makes_not_needed_and_the_references_disagree(
    db_url: str, aconn: AConn, config: dict[str, Any], state: str
) -> None:
    """The contract check on the answer compares both with the names in the shown settings."""
    await operator(aconn)
    source_id = await add(aconn, "synthetic", config=config)
    source = (await build_console(db_url).detail(source_id))["source"]
    assert source["credential_state"] == state
    assert (source["references"] == []) is (state == "not_needed")


# --- criterion 8: runs, removed sources and ids ---------------------------------------------------


async def test_the_newest_fifty_runs(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    source_id, other = await add(aconn, "synthetic"), await add(aconn, "other")
    await run(aconn, other, "backfill", "succeeded", NOW)
    starts = [NOW - timedelta(seconds=n, microseconds=n % 3) for n in range(51)]
    for start in reversed(starts):
        await run(aconn, source_id, "incremental", "succeeded", start)
    source = (await build_console(db_url).detail(source_id))["source"]
    assert [each["started_at"] for each in source["runs"]] == [
        start.strftime("%Y-%m-%dT%H:%M:%S.%fZ") for start in starts[:50]
    ]


async def test_a_removed_source_has_its_runs(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic", schedule="* * * * *", removed_at=NOW)
    await run(aconn, source_id, "backfill", "succeeded", NOW - timedelta(days=1))
    source = (await build_console(db_url).detail(source_id))["source"]
    assert (source["state"], source["removed_at"]) == ("removed", "2026-06-01T12:00:00.000000Z")
    assert len(source["runs"]) == 1
    assert source["next_sync_at"] is None


async def test_any_other_id_is_one_404_that_repeats_nothing(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic")
    known = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"  # with letters, so upper case differs
    await aconn.execute("UPDATE sources SET id = %s WHERE id = %s", (known, source_id))
    console = build_console(db_url)
    assert (await console.get(f"{LIST}/{known}")).status_code == 200  # the control
    reference = raw(await console.get(f"{LIST}/{UNKNOWN}"))
    assert (reference[0], reference[2]) == (404, NOT_FOUND_BODY)
    assert dict(reference[1])["cache-control"] == "no-store"
    for text in (
        known.upper(),
        known.replace("-", ""),
        f"%7B{known}%7D",
        f"urn:uuid:{known}",
        f"{known}%20",
        f"{known}%0A",  # a pattern's `$` matches before a last line break
        f"{known}%2F",
        f"..%2F{known}",
        "a%2Fb%2Fc",
        "%3Cscript%3Ealert(1)%3C%2Fscript%3E",
        "%0A",
        "%00",
        "%FF",
        "x" * 10_000,
        "",
    ):
        response = await console.get(f"{LIST}/{text}")
        assert raw(response) == reference, text[:60]


# --- criterion 10: credentials_left ---------------------------------------------------------------

Prepare = Callable[[Path, UUID], None]


def regular(directory: Path, source_id: UUID) -> None:
    (directory / own(source_id)).write_text("synthetic-value")


def temporary(directory: Path, source_id: UUID) -> None:
    (directory / temporary_name(source_id, "0" * 32)).write_text("synthetic-value")


def folder(directory: Path, source_id: UUID) -> None:
    (directory / own(source_id)).mkdir()


def nothing(directory: Path, source_id: UUID) -> None:
    (directory / own(uuid4())).write_text("another source's")


def gone(directory: Path, source_id: UUID) -> None:
    directory.rmdir()


@pytest.mark.parametrize(
    ("prepare", "left"),
    [(regular, True), (temporary, True), (folder, True), (nothing, False), (gone, True)],
)
async def test_credentials_left_of_a_removed_source(
    db_url: str, aconn: AConn, tmp_path: Path, prepare: Prepare, left: bool
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    removed = await add(aconn, "removed", removed_at=NOW)
    prepare(changes["source_secrets_dir"], removed)
    live = await add(aconn, "live")
    if prepare is not gone:
        prepare(changes["source_secrets_dir"], live)
    console = build_console(db_url, **changes)
    assert (await console.detail(removed))["source"]["credentials_left"] is left
    assert (await console.detail(live))["source"]["credentials_left"] is False


async def test_with_the_directory_unset_nothing_is_said_to_be_left(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    """The documented limit: a file may still be where an earlier setting pointed."""
    await operator(aconn)
    changes = directories(tmp_path)
    removed = await add(aconn, "removed", removed_at=NOW)
    regular(changes["source_secrets_dir"], removed)
    found = await build_console(db_url, secrets_dir=changes["secrets_dir"]).detail(removed)
    assert found["credential_entry"] is False
    assert found["source"]["credentials_left"] is False
    assert os.listdir(changes["source_secrets_dir"])


async def test_answers_beside_each_other_do_not_mix(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    ids = [await add(aconn, f"synthetic-{n}") for n in range(8)]
    console = build_console(db_url)
    found = await asyncio.gather(*(console.detail(each) for each in ids))
    assert [each["source"]["id"] for each in found] == [str(each) for each in ids]
