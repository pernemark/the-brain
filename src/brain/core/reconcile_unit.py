"""One item of a reconcile write transaction, and the catalog change it writes (no I/O)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from uuid import UUID

from brain.core.catalog import assets
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput
from brain.core.catalog.snapshot import AssetState, SeenTo
from brain.core.connector_refusals import RefusedItem
from brain.core.connector_values import DiscoveredItem
from brain.core.content_writes import Confirmed
from brain.core.coverage_policy import reason_ok
from brain.core.engine_counts import Counts
from brain.core.engine_env import Env
from brain.core.item_reads import ERROR, Fetch, FetchMeter, Read
from brain.core.item_writes import revision_for, title_of
from brain.core.job_types import read_clock
from brain.core.reconcile_calc import kind_for, run_key


@dataclass
class Unit:
    """One item of a write transaction, with what reconcile read for it before the lock. ``old`` is
    None for an item that the snapshot does not hold as live."""

    external_id: str
    old: AssetState | None
    item: DiscoveredItem | None = None
    fetch: Fetch | None = None
    read: Read | None = None
    ingest: bool = False
    recheck: bool = False  # fetched only as unconfirmed, denied or lost (M12-22, -26, -93)
    not_stored: bool = False  # the store refused its content, or is asked no more (M12-95)
    delete: bool = False
    refused: RefusedItem | None = None
    held: bool = False  # reconcile neither fetched nor read it: its collection was retired
    confirmed: Confirmed = None  # what the read counts for (M12-100)
    denied: bool = False  # denied when its content was asked for again
    waiting: bool = False  # a limit left its question open: only what its read takes away
    unreached: bool = False  # a limit kept it from being read: only its collection (M12-113)
    listed: DiscoveredItem | None = None  # ``item`` as listed, before ``leave_place``
    history: str | None = None  # what the listing named for its collection (M12-106)


@dataclass
class Writer:
    """``seen_to`` is the last change the snapshot saw (``snapshot.take``); without it every deleted
    item counts as changed since the snapshot."""

    env: Env
    source_id: UUID
    run_id: UUID
    job_attempt: int
    collections: dict[str, UUID] = field(default_factory=dict)
    counts: Counts = field(default_factory=Counts)
    identified: str | None = None
    meter: FetchMeter = field(default_factory=FetchMeter)  # of the attempt
    seen_to: SeenTo | None = None
    histories: dict[str, str] = field(default_factory=dict)  # the listing's, by external id


def refused_unit(env: Env, before: Mapping[str, AssetState], entry: RefusedItem) -> Unit:
    """A listed item the guard refused: listed (never a missing-item deletion), neither fetched nor
    read; its read is ``error``, so an older grant never stays current."""
    assert entry.external_id is not None
    ext = entry.external_id
    return Unit(ext, before.get(ext), read=Read(ERROR, read_clock(env.clock)), refused=entry)


def leave_place(unit: Unit) -> None:
    """The write of the unit names no collection, so the asset stays where it is: a sync has written
    its collection alone since the snapshot (``snapshot.placed``). A failure record moves no asset
    that is there (``catalog.failures``), so an entry that the guard refused needs nothing."""
    if unit.item is not None:
        unit.item = replace(unit.item, collection_id=None)


def change_of(w: Writer, unit: Unit) -> assets.Change:
    """The change a listed item that needs a write is applied as, under the run's key."""
    item, fetch = unit.item, unit.fetch
    assert item is not None
    content = fetch.content if fetch is not None else None
    kind = kind_for(unit.old)
    revision: RevisionInput | None
    if fetch is None:  # a skipped listing: the reason discover gave, under its revision
        if item.source_revision is None and not reason_ok(item.reason):
            # the same rule RevisionInput applies, so a listing without a revision fails as one
            # with it does (per item) and never reaches the coverage rules as a whole-batch error
            raise InvalidInput("a skipped listing needs a reason code")
        revision = (
            None
            if item.source_revision is None
            else RevisionInput(item.source_revision, "skipped", reason=item.reason)
        )
    else:
        revision = revision_for(fetch, item.source_revision, unit.history)
    return assets.Change(
        w.source_id,
        unit.external_id,
        kind,
        run_key(w.run_id, kind),
        path=content.path if content else item.path,
        title=title_of(content, None),  # a listing has no title
        canonical_url=content.canonical_url if content else None,
        collection_id=w.collections.get(item.collection_id or ""),
        revision=revision,
    )
