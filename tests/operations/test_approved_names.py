"""``get_source`` says which secret names the approval holds (``docs/work/M13-45.md``), over
``GET /api/sources/{id}`` and ``POST /mcp``, beside ``onboard show``. Real PostgreSQL and a real
directory for credentials; synthetic data only.

Mutations: the names only of an approval that is for the settings of now; the stored names in the
place of the shown form; the names of the settings in the place of the approval's."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.source_secret_names_policy import source_secret_name
from tests.operations.console_write_support import Bench, make_bench
from tests.operations.mcp_write_support import Doors, doors
from tests.operations.onboard_support import Desk

pytestmark = pytest.mark.anyio
Json = dict[str, Any]
OLD, NEW = "jira_token", "jira_token_new"
MARK = "canary-approved-5d1e"


@pytest.fixture
async def bench(
    desk: Desk, db_url: str, aconn: psycopg.AsyncConnection[Any], tmp_path: Path
) -> Bench:
    """The console beside the command, with directories of its own."""
    base = tmp_path / "console"
    base.mkdir()
    made = await make_bench(db_url, aconn, base)
    desk.setting("source_secrets_dir", str(made.entered))
    return made


@pytest.fixture
async def door(bench: Bench) -> AsyncIterator[Doors]:
    async with doors(bench) as made:
        yield made


def config(*names: str, page: int = 1) -> Json:
    return {"page": page, "refs": [{"token_ref": name} for name in names]}


async def answered(door: Doors, source: Json) -> Json:
    """The source as the tool gives it, which is what the route gives."""
    told = await door.one("get_source", source)
    route = await door.bench.detail(source)
    found: Json = told["source"]
    assert found == route
    return found


async def bound(desk: Desk, source: Json) -> list[str]:
    """``bound`` of ``onboard show``, in the shown form."""
    own = source_secret_name(UUID(source["id"]), "token")
    names = (await desk.ok("show", source["name"]))["bound"]
    return sorted("console:token" if name == own else name for name in names)


def names_of(source: Json) -> list[str]:
    return [each["name"] for each in source["references"]]


async def test_the_former_name_is_there_after_an_edit(desk: Desk, door: Doors) -> None:
    """The steps of issue #940."""
    desk.secret(OLD, MARK)
    source = await door.bench.add("wiki", {"token_ref": OLD})
    await door.bench.approve(source)
    await door.bench.edited(await door.bench.detail(source), {"token_ref": NEW})
    told = await door.call("get_source", source=source["id"])
    assert not told.error, told.text
    assert MARK not in told.text
    found = json.loads(told.text)["source"]
    assert (found["credential_state"], names_of(found)) == ("outdated", [NEW])
    assert found["approved_names"] == [OLD] == await bound(desk, source)


async def test_each_state_of_an_approval(desk: Desk, door: Doors) -> None:
    bench = door.bench

    async def holds(source: Json, names: list[str], state: str) -> None:
        found = await answered(door, source)
        assert (found["approved_names"], found["credential_state"]) == (names, state)
        assert await bound(desk, source) == names

    async def approved(source: Json) -> None:
        await bench.approve(await bench.detail(source))

    async def edited(source: Json, *names: str, page: int = 1) -> None:
        await bench.edited(await bench.detail(source), config(*names, page=page))

    source = await bench.add("wiki", config("one", "two"))
    await holds(source, [], "unapproved")
    await approved(source)
    await holds(source, ["one", "two"], "ready")
    await edited(source, "one", "two", page=2)
    await holds(source, ["one", "two"], "outdated")
    await edited(source, "two", "three")  # one of the two names is left
    await holds(source, ["one", "two"], "outdated")
    await approved(source)
    await holds(source, ["three", "two"], "ready")
    await bench.post(source, "unapprove")
    await holds(source, [], "unapproved")
    await approved(source)
    await bench.ok("DELETE", f"/{source['id']}")
    await holds(source, [], "unapproved")


async def test_an_entered_credential_has_the_form_of_the_references(
    desk: Desk, door: Doors
) -> None:
    source = await door.bench.add("wiki", {"token_ref": "console:token"})
    source = await door.bench.approve(await door.bench.store(source, MARK))
    found = await answered(door, source)
    assert found["approved_names"] == names_of(found) == ["console:token"]
    assert await bound(desk, source) == ["console:token"]
    await door.bench.edited(found, {"token_ref": "mounted"})
    told = await door.call("get_source", source=source["id"])
    assert MARK not in told.text
    assert "ui." not in told.text
    assert (await answered(door, source))["approved_names"] == ["console:token"]


async def test_the_lists_have_no_new_key(door: Doors) -> None:
    source = await door.bench.add("wiki", {"token_ref": OLD})
    await door.bench.approve(source)
    listed = await door.call("list_sources")
    page = await door.bench.ok("GET", "")
    assert not listed.error, listed.text
    assert "approved_names" not in listed.text + json.dumps(page)


async def test_64_names_of_the_longest_kind(door: Doors) -> None:
    """An approval can hold 64 names of 128 characters: a row from before such a name was refused in
    settings (M12-40), so SQL writes it here. They add under 9 KB to the answer for one source,
    beside the 1.1 MB of ``docs/work/M13-plan.md``, "What an answer can cost"."""
    names = [f"n{place:02d}_".ljust(128, "x") for place in range(64)]
    source = await door.bench.add("wiki", {"token_ref": OLD})
    await door.bench.approve(source)
    short = await door.call("get_source", source=source["id"])
    await door.bench.rows(
        "UPDATE source_secret_bindings SET secret_names = %s WHERE source_id = %s",
        names,
        UUID(source["id"]),
    )
    told = await door.call("get_source", source=source["id"])
    assert not told.error, told.text
    found = json.loads(told.text)["source"]
    assert (found["approved_names"], names_of(found)) == (names, [OLD])
    assert len(told.text.encode()) - len(short.text.encode()) < 9_000
