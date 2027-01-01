"""Which listed items reconcile must write, and under which key (pure; no I/O).
 ``needs_ingest(state, item)`` compares the catalog as the reconcile snapshot held it with what
``discover`` lists:

* an item the catalog does not hold, or holds as deleted (a tombstone included), is written (a
  repair ``added``: it creates or restores);
* a live asset whose path differs is written (a rename the source reported without an event);
* a live asset listed in another collection than the stored one is written, whatever the listing's
  status, because the evaluator reads the stored collection (M12-15). A listing that names no
  collection is no move: the catalog keeps the stored one, so it would be fetched every time;
* otherwise a ``skipped`` listing is written only when it names a source revision the current
  revision does not carry (without a revision there is nothing to record);
* otherwise an ``available`` listing is written, that is fetched again, when it names no source
  revision, when the asset has no current revision or a ``failed`` one or a latest logged change
  that failed, or when the source revision differs from the current one. A ``denied`` or
  ``skipped`` current revision at the same source revision is not taken here (M01-9 1): the second
  rule takes the ``denied`` one, and of a ``skipped`` one only the evidence is refreshed.

``unconfirmed(state, item)`` is the second rule (``docs/work/M12-22.md`` decision 2 and
``docs/work/M12-26.md`` decision 1). An item that ``needs_ingest`` leaves alone, so a live asset at
its listed revision, is still **checked again**, that is fetched, when it is listed ``available``
and one of these holds:

* its current revision is ``denied``: the source may answer now. While it does not, every reconcile
  asks again;
* its current revision is ``fetched`` and its coverage says that this content is not confirmed:
  ``stale`` (the source reported a newer revision and gave the stored one) or ``failed`` (a rename,
  say, whose fetch failed). Coverage ``denied`` or ``skipped`` over a ``fetched`` revision is not
  taken: that content is held and served; or
* its current revision is ``fetched`` and the platform no longer has the content (``content_lost``,
  ``docs/work/M12-93.md``). Storing what the fetch brings puts it back, whatever its coverage. While
  the source does not give it, every reconcile asks again.

What the fetch gives is written only when it brings content that confirms or replaces what is stored
(``brain.core.reconcile_write``).

Keys are per run and kind (``reconcile:<run>:<kind>``): a retried job reuses its run, so replaying
a key is a no-op, and a later run's keys are new.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from brain.core.catalog.snapshot import AssetState
from brain.core.connector_values import DiscoveredItem
from brain.core.coverage_policy import FAILED as COVERAGE_FAILED
from brain.core.coverage_policy import STALE

ADDED = "added"
CHANGED = "changed"
DELETED = "deleted"
FAILED = "failed"


def needs_ingest(state: AssetState | None, item: DiscoveredItem) -> bool:
    if state is None or not state.live or state.path != item.path:
        return True
    if item.collection_id is not None and item.collection_id != state.collection:
        return True
    if item.status == "skipped":
        return item.source_revision is not None and state.revision_source != item.source_revision
    if item.source_revision is None:
        return True
    if state.revision_status in (None, "failed", "removed") or state.last_change == "failed":
        return True
    return state.revision_source != item.source_revision


def unconfirmed(state: AssetState | None, item: DiscoveredItem) -> bool:
    """Whether to fetch an item only because its current revision was denied, its coverage says its
    content is not confirmed, or its stored content is lost. A skipped revision is one only while
    its coverage is ``stale``: then the source has something newer (M12-96, amendment 3)."""
    if state is None or item.status != "available" or needs_ingest(state, item):
        return False
    # so it is live, and listed at its current revision
    if state.revision_status == "denied":
        return True
    if state.revision_status == "skipped":
        return state.coverage == STALE
    if state.revision_status != "fetched":
        return False
    return state.coverage in (STALE, COVERAGE_FAILED) or state.content_lost


def only_lost(state: AssetState | None, item: DiscoveredItem) -> bool:
    """Whether the item is fetched for nothing but its lost content."""
    if state is None or not state.content_lost or not unconfirmed(state, item):
        return False
    return not unconfirmed(replace(state, content_lost=False), item)


def needs_fetch(state: AssetState | None, item: DiscoveredItem) -> bool:
    """Whether the item is fetched. Its permissions are then read by themselves, after its content
    (``docs/work/M12-72.md`` decision 7)."""
    return unconfirmed(state, item) or (item.status == "available" and needs_ingest(state, item))


def kind_for(state: AssetState | None) -> str:
    """``added`` creates or restores; ``changed`` updates a live asset."""
    return ADDED if state is None or not state.live else CHANGED


def run_key(run_id: UUID, kind: str) -> str:
    return f"reconcile:{run_id}:{kind}"
