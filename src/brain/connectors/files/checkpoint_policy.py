"""The change-detection checkpoint (pure; ``docs/work/M04-6.md`` decision 7, ``docs/work/M04-8.md``
decision 3, criteria 4; ``docs/work/M04-24.md`` decision 2).

``fs2;<since>;<start>;<phase>;<cursor>``, split at the first four ``;``:

- ``since`` and ``start``: decimal nanoseconds or ``-``. ``since`` is the bound a file's own times
  are compared with to decide whether it is read again (``-``: a full pass, every file is read);
  ``start`` is the backend clock when the pass began (``-``: the previous pass is complete, and
  then the phase is ``w`` and the cursor empty).
- ``phase``: ``w`` while the pass walks the tree, ``s`` while it sweeps the known items; ``m`` and
  ``r`` are the same two phases of a pass whose walk missed something (``PassState.incomplete``).
- ``cursor``: in the walk, the escaped path of the last visited entry (empty: from the start); in
  the sweep, the external id of the last known item checked (empty: from the first).

A value in any other form, an ``fs1`` value of M04-6 included, is None and starts a full pass.
Paths are at most ``walk.MAX_PATH_CHARS`` (3968) characters and external ids at most
``MAX_KEY_BYTES`` (2048) bytes, so a value stays within 4096 characters.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from brain.connectors.files import names_policy
from brain.core import connector_api

PREFIX = "fs2"
NONE = "-"
MAX_DIGITS = 20
WALK: Final = "w"
SWEEP: Final = "s"
Phase = Literal["w", "s"]
# The letter of (phase, incomplete).
LETTERS: Final[dict[tuple[Phase, bool], str]] = {
    (WALK, False): "w",
    (SWEEP, False): "s",
    (WALK, True): "m",
    (SWEEP, True): "r",
}
_PHASES: Final = {letter: found for found, letter in LETTERS.items()}


@dataclass(frozen=True)
class PassState:
    since: int | None
    start: int | None
    phase: Phase = WALK
    cursor: tuple[str, ...] = ()  # the walk's cursor
    after: str | None = None  # the sweep's cursor
    incomplete: bool = False  # the walk of this pass missed something


def _number(text: str) -> tuple[bool, int | None]:
    """(valid, the integer or None for ``-``); canonical decimal only."""
    if text == NONE:
        return True, None
    if (
        not text.isascii()
        or not text.isdigit()
        or len(text) > MAX_DIGITS
        or (text[0] == "0" and text != "0")
    ):
        return False, None
    return True, int(text)


def _walk_cursor(text: str) -> tuple[str, ...] | None:
    cursor = tuple(text.split("/")) if text else ()
    if any(names_policy.decode(segment) is None for segment in cursor):
        return None
    return cursor


def parse(value: str) -> PassState | None:
    """The state a checkpoint value holds, or None for one this connector did not write."""
    parts = value.split(";", 4)
    if len(parts) != 5 or parts[0] != PREFIX or parts[3] not in _PHASES:
        return None
    phase, incomplete = _PHASES[parts[3]]
    (since_ok, since), (start_ok, start) = _number(parts[1]), _number(parts[2])
    if not since_ok or not start_ok:
        return None
    if start is None:
        return PassState(since, None) if parts[3] == "w" and not parts[4] else None
    if phase == SWEEP:
        after = parts[4] or None
        if after is not None and not connector_api.text_ok(after, connector_api.MAX_KEY_BYTES):
            return None
        return PassState(since, start, SWEEP, (), after, incomplete)
    cursor = _walk_cursor(parts[4])
    if cursor is None:
        return None
    return PassState(since, start, WALK, cursor, None, incomplete)


def _text(number: int | None) -> str:
    return NONE if number is None else str(number)


def format_state(state: PassState) -> str:
    cursor = "/".join(state.cursor) if state.phase == WALK else (state.after or "")
    letter = LETTERS[(state.phase, state.incomplete)]
    return ";".join((PREFIX, _text(state.since), _text(state.start), letter, cursor))
