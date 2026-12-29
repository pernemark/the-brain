"""A source that is set up over MCP (M13-39): the steps, what a person does with a request, and
barriers directly before and inside a step. Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from tests.operations.console_write_support import VALUE, shown
from tests.operations.request_tool_support import Bench, Json, Rig
from tests.operations.test_request_confirm import says

A = {"credential_ref": "console:token", "base_url": "https://a.example.org"}
B = {"credential_ref": "console:token", "base_url": "https://b.example.org"}
MOUNTED = {"credential_ref": "mounted", "base_url": "https://a.example.org"}
PLAIN = {"base_url": "https://a.example.org"}

CREDENTIALS: Json = {"action": "credentials", "fields": ["token"]}
APPROVE: Json = {"action": "approve", "references": ["console:token"]}
APPROVE_MOUNTED: Json = {"action": "approve", "references": ["mounted"]}
TEST: Json = {"action": "test"}
ENABLE: Json = {"action": "enable"}
ALL = (CREDENTIALS, APPROVE, TEST, ENABLE)

DONE = ("done", None)
NOT_STARTED = ("not_started", None)


def failed(code: str) -> tuple[str, str]:
    return ("failed", code)


def mount(bench: Bench) -> None:
    """A file of the deployment."""
    path = bench.changes["secrets_dir"] / "mounted"
    path.write_text(VALUE)
    path.chmod(0o600)


async def set_up(rig: Rig, source: Json, *steps: Json) -> int:
    """The client asks; a person has to confirm."""
    found = await rig.ok("set_up_source", **rig.about(source, steps=list(steps or ALL)))
    request = found["request"]
    assert (request["state"], request["needs_person"]) == ("waiting", True)
    return int(request["number"])


async def stored(bench: Bench, source: Json, value: str = VALUE) -> None:
    """A person types the credential, as the page sends it."""
    body = {**shown(await bench.detail(source)), "value": value}
    await bench.ok("PUT", f"/{source['id']}/credentials/token", body)


async def confirm(rig: Rig, number: int) -> None:
    assert await says(rig, await rig.read(number)) == (202, "queued")


async def confirmed(rig: Rig, source: Json, *steps: Json) -> int:
    """Asked for, its credential typed when a step wants one, and confirmed."""
    wanted = steps or ALL
    number = await set_up(rig, source, *wanted)
    if any(step["action"] == "credentials" for step in wanted):
        await stored(rig.bench, source)
    await confirm(rig, number)
    return number


def before(rig: Rig, action: str, change: Callable[[], Awaitable[object]]) -> list[str]:
    """``change`` is made once, directly before the step ``action``; the steps that were reached."""
    actions: Any = rig.performer._steps.actions
    reached: list[str] = []
    for name, real in list(actions.items()):

        async def step(*args: Any, name: str = name, real: Any = real) -> Any:
            if name == action and name not in reached:
                reached.append(name)
                await change()
            else:
                reached.append(name)
            return await real(*args)

        actions[name] = step
    return reached


async def outcomes(rig: Rig, number: int) -> tuple[str, str | None, list[tuple[str, Any]]]:
    return await rig.outcome(number)


async def state_of(bench: Bench, source: Json) -> tuple[bool, bool]:
    """Whether the source is on, and whether it has an approval."""
    ((on, bound),) = await bench.rows(
        "SELECT enabled, EXISTS (SELECT 1 FROM source_secret_bindings AS b "
        "WHERE b.source_id = s.id) FROM sources AS s WHERE id = %s",
        UUID(source["id"]),
    )
    return bool(on), bool(bound)


async def hold() -> None:
    """A call that only a cancellation ends."""
    await asyncio.Event().wait()
