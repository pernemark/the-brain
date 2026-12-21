"""The change-detection checkpoint (pure; ``docs/work/M04-6.md`` decision 7, criterion 9).

``fs1;<since>;<start>;<cursor>``: ``since`` and ``start`` decimal nanoseconds or ``-``, ``cursor``
the escaped path of the last visited entry or empty, split at the first three ``;``. ``since`` is
the lower bound a file's or an ancestor directory's time is compared with (``-``: a full pass);
``start`` is the backend clock when the pass began (``-``: the previous pass is complete). Paths
are at most ``walk.MAX_PATH_CHARS`` (3968) characters, so a value stays within 4096 characters and
``MAX_CHECKPOINT_BYTES``.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.files import names_policy

PREFIX = "fs1"
NONE = "-"
MAX_DIGITS = 20


@dataclass(frozen=True)
class PassState:
    since: int | None
    start: int | None
    cursor: tuple[str, ...]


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


def parse(value: str) -> PassState | None:
    """The state a checkpoint value holds, or None for one this connector did not write."""
    parts = value.split(";", 3)
    if len(parts) != 4 or parts[0] != PREFIX:
        return None
    (since_ok, since), (start_ok, start) = _number(parts[1]), _number(parts[2])
    if not since_ok or not start_ok:
        return None
    cursor = tuple(parts[3].split("/")) if parts[3] else ()
    if any(names_policy.decode(segment) is None for segment in cursor):
        return None
    if start is None and cursor:
        return None
    return PassState(since, start, cursor)


def _text(number: int | None) -> str:
    return NONE if number is None else str(number)


def format_state(state: PassState) -> str:
    return ";".join((PREFIX, _text(state.since), _text(state.start), "/".join(state.cursor)))
