"""``changes`` of the file share: stateless passes with a resumable cursor (``docs/work/M04-6.md``
decisions 6, 7 and 11, criterion 9).

A call with no checkpoint, one it cannot parse, or one whose ``since`` lies after the backend's
clock starts a full pass (``since`` ``-``); a complete-pass checkpoint (``start`` ``-``) starts a
pass with ``start = now_ns()``; any other resumes after its cursor. A page ends incomplete with
``page_size`` changes, or after :data:`VISIT_BUDGET` visited entries or :data:`HASH_BUDGET` bytes
hashed (always after at least one entry), with the cursor at its last visited entry. When the walk
ends the batch is complete and the next ``since`` is ``start - clock_margin_ns``.

Only regular files on the root's volume are reported, as ``added`` on a full pass and ``changed``
on later ones. A candidate that is a hard link or whose link does not fit is reported with the
``meta:`` marker, so ``fetch`` refuses it and the engine hides it (D13). Deletions are observed by
reconcile until M04-8.
"""

from __future__ import annotations

from contextlib import aclosing
from typing import Literal

from brain.connectors.files import checkpoint_policy, links_policy, names_policy, scan_calc
from brain.connectors.files.backend import ShareBackend
from brain.connectors.files.checkpoint_policy import PassState
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.listing import COLLECTION_ID
from brain.connectors.files.scan import Assessed, assess
from brain.connectors.files.walk import Visit, WalkStats, walk
from brain.core import connector_api
from brain.core.connector_api import Change, ChangeBatch, Checkpoint

VISIT_BUDGET = 5000
HASH_BUDGET = 64 * 1024 * 1024


async def _state(backend: ShareBackend, checkpoint: Checkpoint | None) -> PassState:
    now = await backend.now_ns()
    state = None if checkpoint is None else checkpoint_policy.parse(checkpoint.value)
    if state is None or (state.since is not None and state.since > now):
        return PassState(None, now, ())
    if state.start is None:
        return PassState(state.since, now, ())
    return state


def _checkpoint(state: PassState) -> Checkpoint:
    value = checkpoint_policy.format_state(state)
    if not connector_api.text_ok(value, connector_api.MAX_CHECKPOINT_BYTES):
        raise ListingFailed
    return Checkpoint(value)


async def _change(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    state: PassState,
    visit: Visit,
) -> tuple[Change | None, int]:
    """The change a visited entry gives (None if none) and the bytes hashed for it."""
    entry = visit.entry
    if entry.kind != "file" or not entry.same_volume:
        return None, 0
    if not scan_calc.is_candidate(state.since, entry, visit.ancestor_ctimes):
        return None, 0
    path = names_policy.join(visit.segments)
    if path is None:
        return None, 0
    assessed: Assessed | None = Assessed(scan_calc.meta_revision(entry), entry.ctime_ns, 0)
    fits = links_policy.link(config.base_url, visit.segments) is not None
    if entry.links == 1 and fits:
        assessed = await assess(backend, visit, max_bytes)
    if assessed is None:
        return None, 0  # changed while read: the next pass reports it
    item_id = scan_calc.external_id(entry.file_id)
    key = scan_calc.change_key(item_id, path, assessed.revision, assessed.ctime_ns)
    if key is None:
        return None, assessed.hashed
    kind: Literal["added", "changed"] = "added" if state.since is None else "changed"
    title = names_policy.title(entry.name)
    change = Change(kind, item_id, key, path, assessed.revision, title, COLLECTION_ID)
    return change, assessed.hashed


async def changes(
    backend: ShareBackend, config: ShareConfig, max_bytes: int, checkpoint: Checkpoint | None
) -> ChangeBatch:
    state = await _state(backend, checkpoint)
    found: list[Change] = []
    reported: set[str] = set()
    visited = hashed = 0
    async with aclosing(walk(backend, state.cursor, WalkStats())) as visits:
        async for visit in visits:
            visited += 1
            change, size = await _change(backend, config, max_bytes, state, visit)
            hashed += size
            if change is not None and change.external_id not in reported:
                reported.add(change.external_id)
                found.append(change)
            if len(found) >= config.page_size or visited >= VISIT_BUDGET or hashed >= HASH_BUDGET:
                resume = PassState(state.since, state.start, visit.segments)
                return ChangeBatch(found, _checkpoint(resume), False)
    assert state.start is not None  # every pass state has a start
    done = PassState(state.start - backend.clock_margin_ns, None, ())
    return ChangeBatch(found, _checkpoint(done), True)
