"""The kit's rule for a rate limit of the whole source (``docs/work/M12-20.md`` decision 8).

A scenario gives a :class:`LimitSwitch`: ``on`` makes the source refuse every request because the
connector's credential or budget is spent, ``off`` ends that. With it on, each of the four contract
calls must raise ``RateLimited`` (rule ``rate-limited``): any other error, a result, or a shorter
one is a failure, because the engine would record it for an item or trust it. With it off, the same
connector instance must answer all four again, and as it would have without the limit
(``docs/work/M05-21.md`` decision 4): a connector that keeps the limit, or a part of what it met,
after it ended is a failure too. Just before the limit a connector of its own reads the same four
calls from the same checkpoint, and the later answers are compared with these:

* ``fetch``: every field but ``fetched_at``;
* ``permissions``: the principals, not ``read_at``;
* ``discover``: the same collections and items, in any order;
* ``changes``: the same entries in the same order, the checkpoint and both flags.

The item is one last reported other than ``deleted`` whose content and evidence can both be read
before, on a connector of its own too, so the one under test still has nothing kept from it. A
scenario with a switch and no such item is malformed (rule ``scenario``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, fields

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    Connector,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    RateLimited,
    Source,
)
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_evidence import check_evidence, principals_of
from brain.testing.connector_contract_failure import ContractFailure, read

__all__ = ["LimitSwitch", "check_limit", "maybe_await"]

RULE = "rate-limited"
Answer = Mapping[str, object]  # the parts of an answer that are compared, by name


@dataclass(frozen=True)
class LimitSwitch:
    """The two calls, plain or async, that turn a limit of the whole source on and off."""

    on: Callable[[], object]
    off: Callable[[], object]


_ANSWERS: Mapping[str, type] = {
    "changes": ChangeBatch,
    "discover": Discovery,
    "fetch": FetchedItem,
    "permissions": PermissionEvidence,
}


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


async def _answered(name: str, call: Callable[[], Awaitable[object]], when: str) -> object:
    result: object = None
    with suppress(Exception):  # raised below, outside it: the connector's error is no context
        result = await call()
    if type(result) is not _ANSWERS[name]:
        raise ContractFailure(RULE, f"{name} did not answer {when}")
    return result


def _fields(value: object, cls: type, *, but: str | None = None) -> dict[str, object]:
    """The dataclass fields of ``value`` (exactly ``cls``), a ref as the tuple of its own."""
    found: dict[str, object] = {}
    for each in fields(cls):
        if each.name != but:
            held = read(value, each.name, each.name)
            is_ref = type(held) is ItemRef
            found[each.name] = tuple(_fields(held, ItemRef).values()) if is_ref else held
    return found


def _rows(entries: tuple[object, ...], cls: type) -> list[tuple[object, ...]]:
    return [tuple(_fields(value, cls).values()) for value in entries]


def _parts(checks: Checks, result: object) -> Answer:
    """What is compared of an answer. Its exact types are checked first, so no comparison runs code
    of the connector and the kit never stops with a bare error."""
    if isinstance(result, ChangeBatch):
        changes, checkpoint, complete = values.change_batch(result)
        values.batch_text(changes, checkpoint, checks.named)
        return {
            "entries": _rows(changes, Change),
            "checkpoint": checkpoint.value,
            "complete flag": complete,
            "partial flag": result.partial,
        }
    if isinstance(result, Discovery):
        values.discovery(result)
        values.discovery_text(result, checks.named)
        return {
            "collections": Counter(_rows(tuple(result.collections), DiscoveredCollection)),
            "items": Counter(_rows(tuple(result.items), DiscoveredItem)),
        }
    if isinstance(result, FetchedItem):
        values.fetched(result)
        values.fetched_text(result, checks.named)
        if type(result.content) is not bytes:
            raise ContractFailure("content-hash", "the content of an item is not bytes")
        return _fields(result, FetchedItem, but="fetched_at")
    assert isinstance(result, PermissionEvidence)
    label = "the item read after a rate limit"
    check_evidence(result, label, checks.namespaces, None, denied=False)
    return {"principals": {principal.value for principal in principals_of(result, label)}}


def _compare(name: str, before: Answer, after: Answer) -> None:
    for part, value in before.items():
        if after[part] != value:
            raise ContractFailure(RULE, f"{name} gives other {part} once the limit is off")


def _calls(
    connector: Connector, source: Source, checkpoint: Checkpoint | None, ref: ItemRef
) -> dict[str, Callable[[], Awaitable[object]]]:
    """The four contract calls on one connector, in the order they are made."""
    return {
        "changes": lambda: connector.changes(source, checkpoint),
        "discover": lambda: connector.discover(source),
        "fetch": lambda: connector.fetch(source, ref),
        "permissions": lambda: connector.permissions(source, ref),
    }


async def check_limit(
    checks: Checks,
    make_connector: Callable[[], Connector],
    switch: LimitSwitch,
    checkpoint: Checkpoint | None,
) -> int:
    """Run rule ``rate-limited`` on one connector; the number of ``RateLimited`` answers.
    ``checkpoint`` is where the last step's changes ended."""
    ref = await _readable(checks, make_connector())
    first = _calls(make_connector(), checks.source, checkpoint, ref)
    before = {
        name: _parts(checks, await _answered(name, call, "before the limit"))
        for name, call in first.items()
    }
    calls = _calls(make_connector(), checks.source, checkpoint, ref)
    await maybe_await(switch.on())
    try:
        for name, call in calls.items():
            await _refused(name, call)
    finally:
        await maybe_await(switch.off())
    for name, call in calls.items():
        result = await _answered(name, call, "again once the limit was off")
        _compare(name, before[name], _parts(checks, result))
    return len(calls)
