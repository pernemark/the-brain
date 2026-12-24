"""``changes`` of the file share: passes of a walk phase and a sweep phase with a resumable cursor
(``docs/work/M04-6.md`` decisions 6, 7 and 11; ``docs/work/M04-8.md`` decisions 1 to 4 and 6;
``docs/work/M04-24.md``).

State comes from the engine: every call reads the source's known items (``source.known``), and a
view that cannot answer raises ``KnownItemsUnavailable`` (the run fails; nothing is reported or
deleted from a guess). Every call first runs the root guard (``root_guard``).

A call with no checkpoint, one it cannot parse (an ``fs1`` checkpoint of M04-6 included), or one
whose ``since`` lies after the backend's clock starts a full pass (``since`` ``-``: every file is
read again); a complete-pass checkpoint (``start`` ``-``) starts a pass with ``start = now_ns()``;
any other resumes its phase after its cursor.

- Walk phase (``walk_phase``): ``added``, ``changed`` and ``renamed``. When the walk ends the page
  ends too, so the sweep's view holds every change the walk reported; the next checkpoint is the
  sweep's start.
- Sweep phase (``sweep``): ``deleted``, and ``changed`` when the walk of this pass missed something
  (``PassState.incomplete``, carried from page to page to the end of the pass; a new pass starts
  without it): what the sweep keeps is then read again. When it ends the batch is
  complete and the next ``since`` is ``start - clock_margin_ns``.

Every batch of the walk phase is ``partial`` when its own walk left out entries of an unknown
number (``WalkStats.partial``, ``docs/work/M12-44.md``); a batch of the sweep never is. It changes
nothing but the engine's note.

A page ends incomplete with ``page_size`` changes, or after :data:`VISIT_BUDGET` visited entries
or known items, or :data:`HASH_BUDGET` bytes hashed (always after at least one), with the cursor at
its last visited entry or known item. ``discover`` bounds its groups by the same
:data:`HASH_BUDGET` (``docs/work/M12-71.md`` decision 4; ``connector`` hands it on).
"""

from __future__ import annotations

from brain.connectors.files import checkpoint_policy, root_guard, sweep, walk_phase
from brain.connectors.files.backend import ShareBackend
from brain.connectors.files.checkpoint_policy import SWEEP, WALK, PassState
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.page import Budget, Page
from brain.core import connector_api
from brain.core.connector_api import ChangeBatch, Checkpoint, KnownItems

VISIT_BUDGET = 5000
HASH_BUDGET = 64 * 1024 * 1024


async def _state(backend: ShareBackend, checkpoint: Checkpoint | None) -> PassState:
    now = await backend.now_ns()
    state = None if checkpoint is None else checkpoint_policy.parse(checkpoint.value)
    if state is None or (state.since is not None and state.since > now):
        return PassState(None, now)
    if state.start is None:
        return PassState(state.since, now)
    return state


def _checkpoint(state: PassState) -> Checkpoint:
    value = checkpoint_policy.format_state(state)
    if not connector_api.text_ok(value, connector_api.MAX_CHECKPOINT_BYTES):
        raise ListingFailed
    return Checkpoint(value)


async def changes(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    known: KnownItems,
    checkpoint: Checkpoint | None,
) -> ChangeBatch:
    state = await _state(backend, checkpoint)
    await root_guard.check(backend, known)
    if state.phase == SWEEP:
        again = None
        if state.incomplete:
            again = sweep.Again(backend, config, max_bytes, state.since, HASH_BUDGET)
        found, after, ended = await sweep.sweep_page(
            backend, known, state.after, config.page_size, VISIT_BUDGET, again
        )
        if not ended:
            resume = PassState(state.since, state.start, SWEEP, (), after, state.incomplete)
            return ChangeBatch(found, _checkpoint(resume), False)
        assert state.start is not None  # every pass state has a start
        done = PassState(state.start - backend.clock_margin_ns, None)
        return ChangeBatch(found, _checkpoint(done), True)
    page = Page(state.since, incomplete=state.incomplete)
    budget = Budget(config.page_size, VISIT_BUDGET, HASH_BUDGET)
    stop = await walk_phase.walk_page(backend, config, max_bytes, known, page, state.cursor, budget)
    if stop is None:
        resume = PassState(state.since, state.start, SWEEP, incomplete=page.incomplete)
    else:
        resume = PassState(state.since, state.start, WALK, stop, None, page.incomplete)
    return ChangeBatch(page.found, _checkpoint(resume), False, partial=page.partial)
