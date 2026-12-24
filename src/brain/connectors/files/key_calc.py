"""Change keys of the file share (pure; ``docs/work/M04-8.md`` decisions 2 to 4, criterion 4).

- State: ``<state>`` is the SHA-256 (64 lower-case hex) of the framed parts ``external_id``, path,
  revision, ``ctime_ns`` and the evidence: ``known`` followed by every principal in sorted order,
  or the single part ``unknown`` when the facts were read and give unknown evidence, or ``unread``
  when they could not be read (:func:`unread_digest`, ``docs/work/M04-24.md``, amendment). Framing
  (an 8-byte length before each part, :func:`framed`) keeps two part lists from ever
  giving one input.
- Link: ``<link>`` is the SHA-256 of the framed previous key (the view's ``change_key``, or the
  key reported earlier in the same page), or of a fixed marker when there is none.
- Key: ``fs2:<state>:<link>``. Because the link changes with every event of the item, a state that
  recurs (a directory closed, opened and closed again) gets a key no earlier event had, so the
  engine never takes it for a replay; a replayed page reads the same view and gives the same key.
- Deletion: ``fs2d:`` and the SHA-256 of the framed ``deleted``, ``external_id`` and previous key
  (or the marker), unique per event for the same reason.
- :func:`state_of` reads ``<state>`` back only from a key exactly in the ``fs2`` form; any other
  text (``fs2d:``, ``fs1:``, ``reconcile:``, a prefix or suffix) gives ``None``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

KEY_PREFIX = "fs2:"
DELETION_PREFIX = "fs2d:"
KNOWN = "known"
UNKNOWN = "unknown"
UNREAD = "unread"
NO_KEY = "none"
PREVIOUS = "key"
DELETED = "deleted"
_FORM = re.compile(r"fs2:([0-9a-f]{64}):[0-9a-f]{64}", re.ASCII)


def framed(parts: Iterable[str]) -> bytes:
    """Each part as its UTF-8 length (8 bytes, big-endian) followed by its bytes."""
    out = bytearray()
    for part in parts:
        data = part.encode("utf-8", "surrogatepass")
        out += len(data).to_bytes(8, "big") + data
    return bytes(out)


def _digest(parts: Iterable[str]) -> str:
    return hashlib.sha256(framed(parts)).hexdigest()


def evidence_parts(principals: frozenset[str] | None) -> tuple[str, ...]:
    if principals is None:
        return (UNKNOWN,)
    return (KNOWN, *sorted(principals))


def state_digest(
    item_id: str, path: str, revision: str, ctime_ns: int, principals: frozenset[str] | None
) -> str:
    return _digest((item_id, path, revision, str(ctime_ns), *evidence_parts(principals)))


def unread_digest(item_id: str, path: str, revision: str, ctime_ns: int) -> str:
    """The state of a file whose access facts could not be read; no read facts give it."""
    return _digest((item_id, path, revision, str(ctime_ns), UNREAD))


def _previous(previous: str | None) -> tuple[str, ...]:
    return (NO_KEY,) if previous is None else (PREVIOUS, previous)


def link_digest(previous: str | None) -> str:
    return _digest(_previous(previous))


def change_key(state: str, previous: str | None) -> str:
    return f"{KEY_PREFIX}{state}:{link_digest(previous)}"


def deletion_key(item_id: str, previous: str | None) -> str:
    return DELETION_PREFIX + _digest((DELETED, item_id, *_previous(previous)))


def state_of(key: str | None) -> str | None:
    """The ``<state>`` of a key exactly in the ``fs2`` form, else ``None``."""
    if type(key) is not str:
        return None
    found = _FORM.fullmatch(key)
    return None if found is None else found.group(1)
