"""What the tests of the confirmed changes share (M13-25): a client asks by its tool, a person
reads and confirms, and the request is carried out. Synthetic data only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from brain.core.catalog import sources
from tests.core.operator_request_support import put, update
from tests.operations.console_write_support import Bench
from tests.operations.mcp_support import IDENTITIES
from tests.operations.request_tool_support import Json, Rig
from tests.operations.support import OPERATOR

HELPER = "helper"
NAMES = [*IDENTITIES, HELPER]
DONE = ("done", None, [("done", None)])
QUEUED = "state = 'queued', decided_by = %s, decided_at = now()"


async def asked(rig: Rig, tool: str, source: Json | None = None, **arguments: Any) -> int:
    """The client asks: the number of a request that waits for a person."""
    if source is not None:
        arguments = {
            "source": source["id"],
            "expected_digest": source["settings_digest"],
            **arguments,
        }
    found = (await rig.both.ok(tool, **arguments))["request"]  # a tool has a `name` too
    assert (found["state"], found["needs_person"]) == ("waiting", True)
    return int(found["number"])


async def confirmed(rig: Rig, number: int) -> Json:
    """A person reads the request and confirms it. What the person read."""
    seen = await rig.read(number)
    assert (seen["confirmable"], seen["why_not"]) == (True, None), seen
    status, found = await rig.confirm(seen)
    assert status == 202, found
    return seen


async def carried(rig: Rig, number: int) -> Json:
    await confirmed(rig, number)
    assert await rig.outcome(number) == DONE, await rig.get(number)
    return await rig.get(number)


async def in_queue(
    bench: Bench, source: Json | None, *steps: Json, by: str = OPERATOR, asker: str = "operator-mcp"
) -> int:
    """A row that a person has confirmed, put in by the test."""
    about: dict[str, Any] = {"source_id": None, "settings_digest": None}
    if source is not None:
        about = {"source_id": UUID(source["id"]), "settings_digest": source["settings_digest"]}
    number = await put(bench.conn, "waiting", steps=list(steps), asked_by=asker, **about)
    await update(bench.conn, number, QUEUED, by)
    return number


async def collection(bench: Bench, source: Json, external_id: str = "A") -> None:
    await sources.upsert_collection(bench.conn, UUID(source["id"]), external_id, "Shown")


async def retired(bench: Bench, source: Json, external_id: str = "A") -> bool:
    ((found,),) = await bench.rows(
        "SELECT retired_at IS NOT NULL FROM collections WHERE source_id = %s AND external_id = %s",
        UUID(source["id"]),
        external_id,
    )
    return bool(found)


async def identity(bench: Bench, name: str = HELPER) -> bool | None:
    """Whether the identity is enabled; None when there is none."""
    found = await bench.rows("SELECT enabled FROM service_identities WHERE name = %s", name)
    return bool(found[0][0]) if found else None


def refusal(found: Json) -> tuple[str, str | None, Any]:
    """The state, the code and what the report of the one step says was refused."""
    (step,) = found["result"]["steps"]
    return found["state"], found["failed_code"], (step["report"] or {}).get("refused")
