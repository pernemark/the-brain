"""Which of a reconcile's units wait for a question, and what its answer makes of the unit
(``docs/work/M12-100.md``). ``brain.core.reconcile_read`` asks; ``brain.core.reconcile_write``
writes.

A unit with fetched content and a ``known`` read asks for that content. One without content whose
read names somebody new is read twice (``docs/work/M12-104.md``). One that was not fetched asks for
the held text, if its read names somebody whom the current ``known`` evidence lacks, or
there is none, and the listing names the held revision at its path. The comparison only saves the
question: what is recorded is decided under the asset's lock, where :func:`keeps` and
:func:`confirms` are asked.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from brain.core import content_confirm, coverage
from brain.core import coverage_policy as policy
from brain.core.catalog import evidence, held_content
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import ItemRef
from brain.core.content_confirm import Claim, fetched_claim
from brain.core.content_ledger import ConnectionProvider
from brain.core.content_writes import holds_back
from brain.core.item_reads import DENIED, ERROR, GONE, KNOWN, SKIPPED, Fetch, Read
from brain.core.item_writes import behind_source
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Unit, Writer


def _may_ask(unit: Unit) -> bool:
    return (
        not (unit.not_stored or unit.held or unit.delete or unit.refused)
        and unit.item is not None
        and unit.read is not None
        and unit.read.status == KNOWN
    )


async def claims_of(
    connect: ConnectionProvider, source_id: UUID, units: Sequence[Unit]
) -> dict[str, Claim]:
    """The claims of the units that ask, by external id."""
    claims: dict[str, Claim] = {}
    rest: dict[str, Unit] = {}
    for unit in units:
        if not _may_ask(unit):
            continue
        assert unit.item is not None
        assert unit.read is not None
        if unit.fetch is None or unit.fetch.content is None:
            rest[unit.external_id] = unit
        elif (claim := fetched_claim(unit.item.ref, unit.fetch, unit.read)) is not None:
            claims[unit.external_id] = claim
    if not rest:
        return claims
    reads = {ext: unit.read.principals for ext, unit in rest.items() if unit.read is not None}
    async with connect() as conn:
        new = await evidence.naming_new(conn, source_id, reads)
        held = await held_content.of_items(conn, source_id, set(new)) if new else {}
    for ext, names in new.items():
        unit, text = rest[ext], held.get(ext)
        assert unit.item is not None
        assert unit.read is not None
        ref = unit.item.ref
        listed = (unit.item.source_revision, unit.item.path)
        # a question only where the listing says that the source gives the held text
        if unit.fetch is None and text and listed == (text.source_revision, text.path):
            asked = ItemRef(ext, text.path, text.source_revision)
            claims[ext] = Claim(ref, None, unit.read, asked, text.content_hash, names)
        elif text and not (unit.ingest and listed[0] not in (None, text.source_revision)):
            continue  # the held text stays the current one: the read can only take away
        elif unit.recheck and unit.old and unit.old.revision_status == DENIED:
            continue  # it stays denied, which nobody sees whatever is read
        elif not unit.read.at_one_moment:  # nothing to ask, but it is read twice
            claims[ext] = Claim(ref, unit.fetch, unit.read, ref, None, names)
    return claims


def take_answer(unit: Unit, claim: Claim) -> None:
    """What an answered claim makes of its unit."""
    unit.fetch, unit.read = claim.fetch, claim.read
    if claim.not_stored:  # the store refused the second content
        unit.not_stored, unit.fetch = True, None
    elif claim.answer == content_confirm.GONE:  # as at the first fetch
        unit.fetch, unit.delete = Fetch(GONE), True
    elif claim.answer == content_confirm.DENIED:
        unit.denied, unit.read = True, Read(ERROR, claim.read.now)
    else:
        unit.confirmed = claim.confirmed


async def keeps(
    w: Writer,
    conn: psycopg.AsyncConnection[Any],
    unit: Unit,
    current: AssetState | None,
    read: Read,
) -> bool:
    item = unit.item
    assert item is not None
    return await holds_back(
        conn,
        w.source_id,
        unit.external_id,
        current,
        unit.fetch,
        read,
        item.source_revision,
        item.path,
        unit.confirmed,
    )


async def still_skipped(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, current: AssetState | None
) -> None:
    """An item without content that is too large still is ``skipped``, no longer ``stale``: no
    reconcile fetches it again (``docs/work/M12-100.md``, amendment 2)."""
    fetch = unit.fetch
    if (
        current is not None
        and current.revision_status == SKIPPED
        and fetch is not None
        and fetch.status == SKIPPED
    ):
        step = policy.Step(policy.SKIPPED, fetch.reason)
        await coverage.record(conn, current.id, (step,), read_clock(w.env.clock))


async def confirms(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> bool:
    """Whether the new fetch of an unconfirmed item brought content that is not behind the
    listing. Asked under the lock."""
    item, fetch = unit.item, unit.fetch
    assert item is not None
    return (
        fetch is not None
        and fetch.content is not None
        and not await behind_source(
            conn, w.source_id, unit.external_id, item.source_revision, fetch
        )
    )
