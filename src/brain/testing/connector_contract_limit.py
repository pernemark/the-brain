"""The kit's rule for a rate limit of the whole source (``docs/work/M12-20.md`` decision 8).

A scenario gives a :class:`LimitSwitch`: ``on`` makes the source refuse every request because the
connector's credential or budget is spent, ``off`` ends that. With it on, each of the four contract
calls must raise ``RateLimited`` (rule ``rate-limited``): any other error, a result, or a shorter
one is a failure, because the engine would record it for an item or trust it. With it off, the same
connector instance must answer all four again: a connector that keeps the limit, or an empty
listing, after it ended is a failure too.

The item is one last reported other than ``deleted`` whose content and evidence can both be read
just before, on a connector of its own, so the one under test still has nothing kept from it. A
scenario with a switch and no such item is malformed (rule ``scenario``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass

from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Connector,
    Discovery,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    RateLimited,
)
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_failure import ContractFailure

__all__ = ["LimitSwitch", "check_limit", "maybe_await"]

RULE = "rate-limited"


@dataclass(frozen=True)
class LimitSwitch:
    """The two calls, plain or async, that turn a limit of the whole source on and off."""

    on: Callable[[], object]
    off: Callable[[], object]


async def maybe_await(value: object) -> None:
    if isinstance(value, Awaitable):
        await value


async def _readable(checks: Checks, connector: Connector) -> ItemRef:
    """The last reported ref of a live item whose content and evidence ``connector`` can read."""
    for external_id, ref in sorted(checks.ref_of.items()):
        if checks.last_kind[external_id] == "deleted":
            continue
        with suppress(Exception):  # denied, failing, too large or unknown: another item will do
            await connector.fetch(checks.source, ref)
            await connector.permissions(checks.source, ref)
            return ref
    raise ContractFailure("scenario", "a rate limit needs a live item that can be read")


async def _refused(name: str, call: Callable[[], Awaitable[object]]) -> None:
    detail = f"{name} gave a result while the source was limited"
    try:
        await call()
    except RateLimited:
        return
    except Exception:
        detail = f"{name} raised an exception other than RateLimited while the source was limited"
    raise ContractFailure(RULE, detail)


async def _answered(name: str, call: Callable[[], Awaitable[object]], expected: type) -> object:
    result: object = None
    with suppress(Exception):  # raised below, outside it: the connector's error is no context
        result = await call()
    if type(result) is not expected:
        raise ContractFailure(RULE, f"{name} did not answer again once the limit was off")
    return result


async def check_limit(
    checks: Checks,
    make_connector: Callable[[], Connector],
    switch: LimitSwitch,
    checkpoint: Checkpoint | None,
    discovered: int,
) -> int:
    """Run rule ``rate-limited`` on one connector; the number of ``RateLimited`` answers.

    ``checkpoint`` is where the last step's changes ended, and ``discovered`` how many items
    ``discover`` listed then, so a listing the limit cut short is seen after it too.
    """
    ref = await _readable(checks, make_connector())
    connector = make_connector()
    source = checks.source
    calls: tuple[tuple[str, Callable[[], Awaitable[object]], type], ...] = (
        ("changes", lambda: connector.changes(source, checkpoint), ChangeBatch),
        ("discover", lambda: connector.discover(source), Discovery),
        ("fetch", lambda: connector.fetch(source, ref), FetchedItem),
        ("permissions", lambda: connector.permissions(source, ref), PermissionEvidence),
    )
    await maybe_await(switch.on())
    try:
        for name, call, _ in calls:
            await _refused(name, call)
    finally:
        await maybe_await(switch.off())
    for name, call, expected in calls:
        result = await _answered(name, call, expected)
        if isinstance(result, Discovery):
            values.discovery(result)  # exact types first: the kit never stops with a bare error
            if len(result.items) != discovered:
                raise ContractFailure(RULE, "discover lists other items once the limit is off")
    return len(calls)
