"""In which order a reconcile reads the listed items (pure; ``docs/work/M05-22.md`` decisions 1, 2).

``in_order`` puts them in three groups, and equal items keep the order of the listing:

1. live items with current evidence, whatever its status, the oldest ``read_at`` first;
2. items with no live asset, or with one that has no evidence;
3. **covered** items, the oldest first.

So a reconcile that meets a rate limit has read what waited longest, and the next attempt, or the
next run, goes on from there: no visible item waits for more than one round over all of them.

``covered`` says that an item was read for this job already, by an earlier attempt or by a sync: its
asset is live, it needs no fetch (``needs_ingest`` and ``unconfirmed`` are both false) and its
current evidence is ``known`` or ``unknown`` and not older than the job. ``error`` never covers: a
sync may have hidden the item at a limit, which the reconcile is there to lift. Covered items are
still read, last, while the source answers; a limit at one of them leaves nothing undone. They are
not read in an attempt that leaves an item without its new content (``docs/work/M12-95.md``
decision 6): the job is tried again, and the next attempt would read the whole source once more.

``parts`` cuts a slice of them into what is read together (``docs/work/M12-72.md`` decision 7).
It keeps the order. An item that is fetched is a part by itself, so its permissions are read after
its content, and the items before it are read before it. No part holds both covered items and
others, because the part that meets a limit decides how the run ends.

Nothing here decides who may see content, and no principal is seen here.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from brain.core.catalog.evidence import CurrentEvidence
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_evidence_group import MAX_EVIDENCE_GROUP
from brain.core.connector_refusals import RefusedItem
from brain.core.connector_values import DiscoveredItem
from brain.core.reconcile_calc import needs_fetch, needs_ingest, unconfirmed

COVERING = ("known", "unknown")


@dataclass(frozen=True)
class ReadOrder:
    """The listed items in the order they are read; from ``covered_from`` on they are covered."""

    items: list[DiscoveredItem]
    covered_from: int


def covered(
    state: AssetState | None,
    item: DiscoveredItem,
    evidence: CurrentEvidence | None,
    job_created_at: datetime,
) -> bool:
    return (
        state is not None
        and evidence is not None
        and evidence.status in COVERING
        and evidence.read_at >= job_created_at
        and not needs_ingest(state, item)  # so it is live
        and not unconfirmed(state, item)
    )


def in_order(
    items: Sequence[DiscoveredItem],
    before: Mapping[str, AssetState],
    evidence: Mapping[UUID, CurrentEvidence],
    job_created_at: datetime,
) -> ReadOrder:
    """``evidence`` is by asset id, from the same snapshot as ``before``."""
    dated: list[tuple[datetime, DiscoveredItem]] = []
    undated: list[DiscoveredItem] = []
    last: list[tuple[datetime, DiscoveredItem]] = []
    for item in items:
        state = before.get(item.ref.external_id)
        current = None if state is None or not state.live else evidence.get(state.id)
        if current is None:
            undated.append(item)
        elif covered(state, item, current, job_created_at):
            last.append((current.read_at, item))
        else:
            dated.append((current.read_at, item))
    first = [*_oldest_first(dated), *undated]
    return ReadOrder([*first, *_oldest_first(last)], len(first))


def listed_names(items: Sequence[DiscoveredItem], refused: Iterable[RefusedItem]) -> set[str]:
    """The external ids the listing named: a refused item counts as listed, if it has one."""
    names = {item.ref.external_id for item in items}
    names.update(entry.external_id for entry in refused if entry.external_id is not None)
    return names


def unlisted(before: Iterable[str], names: Container[str]) -> list[str]:
    """The ids of ``before`` that are not in ``names``, sorted."""
    return sorted(ext for ext in before if ext not in names)


def _oldest_first(items: list[tuple[datetime, DiscoveredItem]]) -> list[DiscoveredItem]:
    return [item for _, item in sorted(items, key=lambda entry: entry[0])]  # a stable sort


def parts(
    items: Sequence[DiscoveredItem],
    before: Mapping[str, AssetState],
    covered_from: int,
    most: int = MAX_EVIDENCE_GROUP,
) -> list[list[DiscoveredItem]]:
    """``items`` in parts of at most ``most``, those from ``covered_from`` on by themselves."""
    found: list[list[DiscoveredItem]] = []
    alone = True  # the last part takes no further item
    for index, item in enumerate(items):
        fetched = needs_fetch(before.get(item.ref.external_id), item)
        if alone or fetched or index == covered_from or len(found[-1]) >= most:
            found.append([])
        found[-1].append(item)
        alone = fetched
    return found
