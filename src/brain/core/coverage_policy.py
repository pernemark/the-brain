"""The coverage rules (spec D9; M02-6 criteria 2 and 3, amendments M01-9 1 and 2). Pure: no I/O.

Each live asset has exactly one state; an asset that is deleted, or a tombstone, has none.

* ``discovered``: known from ``discover`` or ``changes``, not yet fetched.
* ``indexed``: the current revision was fetched and stored (M08 adds the search index).
* ``stale``: the source reports a newer revision, or reconcile no longer confirms the stored one,
  and it has not been fetched again. Reason ``newer_revision``.
* ``denied``: the source refused access (reason ``denied``).
* ``skipped``: the source reported it skipped, or it is over the size limit; the reason is the rule.
* ``failed``: the fetch or the store failed; the reason is the error class.

``next_state(current, event)`` is the whole table (``None`` is no row). An event is one of:
``discovered`` (seen by ``discover`` or ``changes``), ``restored`` (an ``added`` that brings a
deleted asset or a tombstone back), ``newer_seen``, ``fetched``, ``denied``, ``skipped``,
``failed`` and ``deleted`` (the row goes: a deleted asset is counted in no state). A change the
catalog ignores (a stale ``changed`` on a deleted asset) is no event: it causes no transition.

``newer_seen`` makes any asset that has a row and has been seen before ``stale`` (stored content
may be behind the source); an asset with no row, or only discovered, stays ``discovered``.

Reasons are fixed codes (an error class, ``denied``, a rule), never exception text. The three
events that need one carry it in their ``Step``; it is checked here, so no caller can store text of
its own choosing without passing the same checks as ``asset_revisions.reason``.

``observation_steps`` turns what the engine saw of one item (the change kind the catalog applied
and what the fetch outcome was) into the events, in order; the recorder folds them and writes the
final state once, in the transaction of the catalog change (``brain.core.coverage``).
"""

from __future__ import annotations

from typing import NamedTuple

DISCOVERED = "discovered"
INDEXED = "indexed"
STALE = "stale"
DENIED = "denied"
SKIPPED = "skipped"
FAILED = "failed"
STATES = (DISCOVERED, INDEXED, STALE, DENIED, SKIPPED, FAILED)

RESTORED = "restored"
FETCHED = "fetched"
NEWER_SEEN = "newer_seen"
DELETED = "deleted"
EVENTS = (DISCOVERED, FETCHED, NEWER_SEEN, DENIED, SKIPPED, FAILED, DELETED, RESTORED)

NEWER_REVISION = "newer_revision"
REASONED = (DENIED, SKIPPED, FAILED)  # the events (and states) that carry a reason from outside
MAX_REASON_CHARS = 200


class InvalidTransition(ValueError):
    """An unknown state or event, or a reason that is missing, unexpected or not a code."""


class Coverage(NamedTuple):
    state: str
    reason: str | None


class Step(NamedTuple):
    event: str
    reason: str | None = None


Row = dict[str | None, str | None]


def _all_to(state: str | None) -> Row:
    return dict.fromkeys((None, *STATES), state)


def _row(none: str, **by_state: str) -> Row:
    """``none`` for no row, then the next state of each of the six (keyed by name)."""
    row: Row = {None: none}
    row.update({state: by_state[state] for state in STATES})
    return row


_TABLE: dict[str, Row] = {
    # Seen again by discover or changes: a row that exists keeps its state.
    DISCOVERED: _row(DISCOVERED, **{state: state for state in STATES}),
    # An added that restores: the asset re-enters discovered, with a new row if it had none.
    RESTORED: _all_to(DISCOVERED),
    FETCHED: _all_to(INDEXED),
    # Stored content, or an earlier outcome, may be behind the source: stale. Nothing known yet
    # (no row, or only discovered): still discovered.
    NEWER_SEEN: _row(DISCOVERED, **dict.fromkeys(STATES, STALE)) | {DISCOVERED: DISCOVERED},
    DENIED: _all_to(DENIED),
    SKIPPED: _all_to(SKIPPED),
    FAILED: _all_to(FAILED),
    DELETED: _all_to(None),
}


def next_state(current: str | None, event: str) -> str | None:
    """The state after ``event`` (``None``: no row, counted in no state)."""
    if type(event) is not str or event not in _TABLE:
        raise InvalidTransition("unknown coverage event")
    if current is not None and (type(current) is not str or current not in STATES):
        raise InvalidTransition("unknown coverage state")
    return _TABLE[event][current]


def reason_ok(reason: object) -> bool:
    """A reason is exactly ``str``, not blank, within the length of ``asset_revisions.reason``,
    without NUL, and text the database can store (it encodes to UTF-8: no lone surrogate)."""
    return (
        type(reason) is str
        and bool(reason.strip())
        and len(reason) <= MAX_REASON_CHARS
        and "\x00" not in reason
        and _encodes(reason)
    )


def _encodes(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def transition(current: Coverage | None, step: Step) -> Coverage | None:
    """The state and reason after one step; ``None`` after ``deleted``."""
    state = next_state(None if current is None else current.state, step.event)
    if step.event in REASONED:
        if not reason_ok(step.reason):
            raise InvalidTransition("this coverage event needs a reason code")
        return Coverage(str(state), step.reason)
    if step.reason is not None:
        raise InvalidTransition("this coverage event carries no reason")
    if state is None:
        return None
    if step.event == DISCOVERED and current is not None:
        return current  # already known: nothing to say about it
    return Coverage(state, NEWER_REVISION if state == STALE else None)


def fold(current: Coverage | None, steps: tuple[Step, ...]) -> Coverage | None:
    """The state and reason after all steps, in order."""
    for step in steps:
        current = transition(current, step)
    return current


def may_lag(reported: str | None, fetched: str) -> bool:
    """Whether the fetched revision can be behind what the source reported (it names another one).

    Revisions are opaque, so only equality is known. Whether the fetch really is behind is decided
    by the caller: the fetched revision must already have been stored before this change.
    """
    return reported is not None and reported != fetched


_OPENING = {"added": DISCOVERED, "restored": RESTORED, "changed": NEWER_SEEN, "renamed": NEWER_SEEN}
_OUTCOMES = {"fetched": FETCHED, "denied": DENIED, "skipped": SKIPPED, "failed": FAILED}


def observation_steps(
    kind: str, outcome: str, reason: str | None = None, *, behind: bool = False
) -> tuple[Step, ...]:
    """The events for one change the catalog applied.

    ``kind`` is the kind the catalog logged (``added``, ``restored``, ``changed``, ``renamed``;
    ``deleted`` gives the one ``deleted`` event; ``ignored`` gives none). ``outcome`` is what the
    fetch gave: ``fetched``, ``denied``, ``skipped`` or ``failed`` (with its ``reason``). A fetched
    item that is ``behind`` the revision the source reported is still ``newer_seen``, not fetched.
    """
    if kind == "ignored":
        return ()
    if kind == "deleted":
        return (Step(DELETED),)
    if kind not in _OPENING or outcome not in _OUTCOMES:
        raise InvalidTransition("unknown change kind or fetch outcome")
    if outcome == "fetched":
        closing = Step(NEWER_SEEN if behind else FETCHED)
    else:
        closing = Step(_OUTCOMES[outcome], reason)
    return (Step(_OPENING[kind]), closing)
