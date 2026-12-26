"""The console reads no more settings than it shows (``docs/work/M13-28.md`` decision 6, criterion
6): 20 sources with the largest settings a client may write, as many removed ones, and one small
one. Real PostgreSQL. No limit in seconds: what was read is counted. Synthetic data only."""

from __future__ import annotations

import gc
from typing import Any
from uuid import UUID

import pytest

from brain.operations.console_settings_policy import settings_digest
from tests.operations.console_support import add
from tests.operations.console_write_support import NOW, Bench
from tests.operations.reading_support import Readings, add_large, parsed_now, size_of

pytestmark = pytest.mark.anyio

COUNT = 20
SMALL = "small"


async def crowded(bench: Bench) -> tuple[Bench, Readings, UUID, dict[str, UUID]]:
    """The console over the crowd, its readings, the small source and the large ones by name."""
    large = {}
    for place in range(COUNT):
        large[f"large-{place:02}"] = await add_large(
            bench.conn, f"large-{place:02}", connector_type=bench.type, enabled=False
        )
        await add_large(bench.conn, f"gone-{place:02}", connector_type=bench.type, removed_at=NOW)
    config = {"mark": SMALL, "seeds": []}
    small = await add(bench.conn, SMALL, connector_type=bench.type, config=config)
    readings = Readings(bench.url)
    return bench.rebuilt(connections=readings.connections), readings, small, large


async def test_the_answers_about_one_source_read_its_settings_alone(bench: Bench) -> None:
    console, readings, small, large = await crowded(bench)
    # One that cannot be read changes nothing for the others.
    await bench.conn.execute(
        "UPDATE sources SET config = config || jsonb_build_object('n', %s::numeric) WHERE id = %s",
        ("7" * 5000, large["large-00"]),
    )
    path = f"/{small}"
    readings.clear()
    source: dict[str, Any] = (await console.ok("GET", path))["source"]
    assert readings.seen == [(SMALL, await size_of(bench.conn, small))]  # once, to the byte

    readings.clear()
    source = (await console.ok("POST", f"{path}/disable", {}))["source"]
    assert set(readings.marks) == {SMALL}
    readings.clear()
    edited = await console.edited(source, {"mark": SMALL, "a": 1})
    assert set(readings.marks) == {SMALL}
    assert edited["settings"] == {"mark": SMALL, "a": 1}
    readings.clear()
    await console.ok("DELETE", path)
    assert set(readings.marks) == {SMALL}
    readings.clear()
    removed = (await console.ok("GET", path))["source"]  # a removed one shows its own settings
    assert (removed["settings"], removed["credential_state"]) == (edited["settings"], "not_needed")
    assert readings.marks == [SMALL]


async def test_the_list_reads_each_source_once_and_no_removed_one(bench: Bench) -> None:
    console, readings, small, large = await crowded(bench)
    readings.clear()
    listed = {each["id"]: each for each in (await console.ok("GET", ""))["sources"]}
    assert readings.marks == [*sorted(large), SMALL]
    statements = len(readings.statements)
    for source_id in (small, *large.values()):
        detail = (await console.ok("GET", f"/{source_id}"))["source"]
        assert detail["settings_digest"] == listed[str(source_id)]["settings_digest"]
    removed = [each for each in listed.values() if each["state"] == "removed"]
    assert len(removed) == COUNT
    for each in removed:
        assert (each["settings_digest"], each["credential_state"]) == (None, "outdated")

    for place in range(100):
        await add(bench.conn, f"more-{place}", config={"mark": f"more-{place}"}, removed_at=NOW)
    readings.clear()
    assert len((await console.ok("GET", ""))["sources"]) == len(listed) + 100
    assert readings.marks == [*sorted(large), SMALL]
    assert len(readings.statements) == statements


async def test_the_list_holds_the_parsed_settings_of_one_source_at_a_time(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    console, _, _, large = await crowded(bench)
    held: list[int] = []

    def digest(*args: Any) -> str:
        held.append(parsed_now())
        return settings_digest(*args)

    monkeypatch.setattr("brain.operations.console_routes.settings_digest", digest)
    gc.collect()
    before = parsed_now()
    await console.ok("GET", "")
    assert held == [before + 1] * (len(large) + 1)


async def test_a_person_can_remove_every_large_one(bench: Bench) -> None:
    """Without SQL: each opens, and the list has one less after each removal."""
    console, _, _, large = await crowded(bench)
    left = len(large) + 1
    for source_id in large.values():
        detail = (await console.ok("GET", f"/{source_id}"))["source"]
        assert len(detail["settings"]["zeros"]) > 20_000
        await console.ok("DELETE", f"/{source_id}")
        left -= 1
        listed = (await console.ok("GET", ""))["sources"]
        assert sum(each["state"] != "removed" for each in listed) == left
    assert left == 1
