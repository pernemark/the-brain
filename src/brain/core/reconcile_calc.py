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
  ``skipped`` current revision at the same source revision is not retried: the source has denied
  or skipped it, and only the evidence is refreshed (M01-9 1).

Keys are per run and kind (``reconcile:<run>:<kind>``): a retried job reuses its run, so replaying
a key is a no-op, and a later run's keys are new.
"""

from __future__ import annotations

from uuid import UUID

from brain.core.catalog.snapshot import AssetState
from brain.core.connector_values import DiscoveredItem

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
    if state.revision_status in (None, "failed") or state.last_change == "failed":
        return True
    return state.revision_source != item.source_revision


def kind_for(state: AssetState | None) -> str:
    """``added`` creates or restores; ``changed`` updates a live asset."""
    return ADDED if state is None or not state.live else CHANGED


def run_key(run_id: UUID, kind: str) -> str:
    return f"reconcile:{run_id}:{kind}"
