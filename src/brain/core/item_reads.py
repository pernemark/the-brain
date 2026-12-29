"""What the engine reads for one item: its content (stored at once) and its permissions.

``fetch_item`` calls ``fetch``, adds the length of the content to the attempt's ``FetchMeter``, then
``put`` of the content (always: it never asks ``exists`` to skip ``put``, which also completes a
missing ledger row, and passes the connector's media type), and returns what the revision needs
without the bytes. Which outcome is which (M02-8 3, M02-10 1):

* ``ItemTooLarge`` (caught before ``ContractViolation``, which it subclasses) is ``skipped`` with
  the reason ``max_item_bytes``;
* any other ``ContractViolation`` is ``failed`` with ``contract_violation``;
* ``ItemDenied`` is ``denied``; ``ItemGone`` is ``gone`` (the caller applies a deletion);
* ``RateLimited`` is let through: a limit of the whole source says nothing about the item, so it is
  never recorded as one of these (``docs/work/M12-20.md`` decision 3);
* any other ``ConnectorError`` is ``failed`` with its class name (never its text).

An exception from ``put`` is not caught here. ``brain.core.store_refusals`` takes a refusal of the
content store, which leaves only this item without its content (``docs/work/M12-95.md``); any other,
one of the database in the ledger too, ends the batch or the attempt.
``read_permissions`` lets ``RateLimited`` through too, turns ``PermissionUnknown`` into ``unknown``
and any other error into ``error`` (D5); neither carries principals. Cancellation is never caught.

``read_group`` reads the permissions of several items in one call (``docs/work/M12-72.md``
decisions 5 and 6). A call that ends in an error answers for no item: each is then read by itself,
once, as ``read_each`` does it. A rate limit ends the reads: the items it did not reach have none.

No database connection is held here (``put`` opens its own for the ledger row).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from brain.core import engine_reasons as reasons
from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    PermissionUnknown,
    RateLimited,
    Source,
)
from brain.core.connector_evidence_check import CheckedEvidence
from brain.core.content_store import ContentIntegrityError, ContentStore
from brain.core.job_types import read_clock

logger = logging.getLogger(__name__)

FETCHED = "fetched"
DENIED = "denied"
SKIPPED = "skipped"
FAILED = "failed"
GONE = "gone"

KNOWN = "known"
UNKNOWN = "unknown"
ERROR = "error"


class ItemCalls(Protocol):
    """The two calls read here: a ``CheckedConnector`` or the engine's bound one."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem: ...

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence: ...


class GroupCalls(ItemCalls, Protocol):
    """Also the call for several items: the engine's bound connector, if its connector has it."""

    async def permissions_of(
        self, source: Source, refs: tuple[ItemRef, ...]
    ) -> CheckedEvidence: ...


@dataclass
class FetchMeter:
    """The bytes one attempt of a run fetched, and how many of them its run row holds (M12-21)."""

    fetched: int = 0
    written: int = 0

    @property
    def pending(self) -> int:
        """What the next write of the run row adds."""
        return self.fetched - self.written

    def wrote(self, size: int) -> None:
        """A write that added ``size`` bytes committed."""
        self.written += size


@dataclass(frozen=True)
class Content:
    """What a stored item says about itself (the bytes are in the store, not here)."""

    source_revision: str
    path: str
    title: str
    canonical_url: str
    media_type: str
    owner: str | None
    fetched_at: datetime
    content_hash: str


@dataclass(frozen=True)
class Fetch:
    status: str
    content: Content | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Read:
    """One read of an item's permissions. ``now`` is the platform clock at the call (D5)."""

    status: str
    now: datetime
    principals: tuple[str, ...] = ()
    read_at: datetime | None = None
    at_one_moment: bool = False  # as the evidence says it: then one read is enough (M12-104)
    left_out: bool = False  # two reads differ and somebody was left out for it (M12-104)


@dataclass(frozen=True)
class Reads:
    """The reads of several items' permissions, by external id. An item that is missing was not
    reached because of ``limit``; without one, none is missing."""

    found: dict[str, Read]
    limit: RateLimited | None = None


def _content(item: FetchedItem, content_hash: str) -> Content:
    return Content(
        item.source_revision,
        item.path,
        item.title,
        item.canonical_url,
        item.media_type,
        item.owner,
        item.fetched_at,
        content_hash,
    )


async def fetch_item(
    connector: ItemCalls, source: Source, ref: ItemRef, store: ContentStore, meter: FetchMeter
) -> Fetch:
    try:
        item = await connector.fetch(source, ref)
    except RateLimited:
        raise
    except ItemTooLarge:  # before ContractViolation: it is one
        return Fetch(SKIPPED, reason=reasons.MAX_ITEM_BYTES)
    except ContractViolation:
        return Fetch(FAILED, reason=reasons.CONTRACT_VIOLATION)
    except ItemDenied:
        return Fetch(DENIED, reason=reasons.DENIED)
    except ItemGone:
        return Fetch(GONE)
    except ConnectorError as error:
        return Fetch(FAILED, reason=reasons.reason_of(error))
    meter.fetched += len(item.content)  # before the store: what was fetched counts
    blob = await store.put(item.content, item.media_type)
    if blob.content_hash != item.content_hash:
        raise ContentIntegrityError  # the store holds something else than was sent
    return Fetch(FETCHED, _content(item, blob.content_hash))


async def read_permissions(
    connector: ItemCalls, source: Source, ref: ItemRef, clock: Callable[[], datetime]
) -> Read:
    try:
        evidence = await connector.permissions(source, ref)
    except RateLimited:
        raise
    except PermissionUnknown:
        return Read(UNKNOWN, read_clock(clock))
    except Exception:  # any other failure of the read is error evidence (criterion 5)
        return Read(ERROR, read_clock(clock))
    return Read(
        KNOWN,
        read_clock(clock),
        tuple(evidence.principal_strings()),
        evidence.read_at,
        evidence.at_one_moment,
    )


async def read_each(
    connector: ItemCalls, source: Source, refs: Iterable[ItemRef], clock: Callable[[], datetime]
) -> Reads:
    """``read_permissions`` of one item after the other, up to a rate limit."""
    found: dict[str, Read] = {}
    for ext, ref in [(ref.external_id, ref) for ref in refs]:  # the ids before any call
        try:
            found[ext] = await read_permissions(connector, source, ref, clock)
        except RateLimited as error:
            return Reads(found, error)
    return Reads(found)


async def read_group(
    connector: GroupCalls,
    source: Source,
    refs: tuple[ItemRef, ...],
    clock: Callable[[], datetime],
) -> Reads:
    """The permissions of ``refs`` in one call; item by item when that call fails."""
    checked: CheckedEvidence | None = None
    failed = ""
    try:
        checked = await connector.permissions_of(source, refs)
    except RateLimited as error:
        return Reads({}, error)
    except Exception as error:
        failed = reasons.reason_of(error)  # logged below, outside this block: no context there
    if checked is None:  # nothing of the call counts
        logger.warning(
            "a call for several items failed; each is asked for by itself",
            extra={"fields": {"source_id": str(source.id), "count": len(refs), "error": failed}},
        )
        return await read_each(connector, source, refs, clock)
    now = read_clock(clock)
    answers = checked.answers.items()
    found = {
        ext: Read(a.status, now, a.principals, a.read_at, a.at_one_moment) for ext, a in answers
    }
    return Reads(found, checked.limit)


class ReadCalls(GroupCalls, Protocol):
    @property
    def answers_groups(self) -> bool: ...


async def read_many(
    connector: ReadCalls,
    source: Source,
    refs: tuple[ItemRef, ...],
    clock: Callable[[], datetime],
) -> Reads:
    """The permissions of ``refs``: one call for several items, where the connector has it."""
    if connector.answers_groups and len(refs) > 1:
        return await read_group(connector, source, refs, clock)
    return await read_each(connector, source, refs, clock)
