"""Parsers of Git's own output for the mirror store's sync (pure; ``docs/work/M05-7.md`` 3, 7, 11).

- :func:`negotiated_v2`: a trace2 event file (JSON lines) shows the smart protocol, version 2,
  negotiated by the top-level process. Each line is parsed as a JSON object and its fields are
  compared exactly (the value is the JSON string ``"2"``); a substring never counts, and unknown or
  malformed lines are ignored.
- :func:`version_of`: the ``git version`` line, strictly.
- :func:`remote_heads`: ``ls-remote --heads`` output (``<sha>\\t<refname>`` lines), keeping only
  the requested branches matched on their full refname.
- :func:`local_heads`: ``for-each-ref`` output of ``%(objectname) %(refname)`` lines.
- :func:`previous_refs`: the same for ``refs/brain/previous/<index>`` only, the index in its
  canonical decimal form (``docs/work/M05-9.md`` decision 5).
- :func:`synced_ref`: the same for the one ref ``refs/brain/synced`` (``docs/work/M05-14.md``
  decision 3); its malformed output is ``MirrorFailed("integrity")``.
- :func:`merge_base_related`: a ``merge-base`` answer as related, unrelated or a failure.
- :func:`no_loose_objects`: ``count-objects -v`` reports ``count: 0``.

Other malformed output is :class:`MirrorFailed` (``git``); no error carries a byte of it.
"""

from __future__ import annotations

import json
import re

from brain.core.connector_errors import MirrorFailed
from brain.core.git_ref_policy import MAX_BRANCHES, sha_ok

MAX_TRACE_BYTES = 4 * 1024 * 1024
MIN_VERSION = (2, 37, 0)
_VERSION = re.compile(
    rb"git version ([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})(\.[A-Za-z0-9.]{1,40})?\n"
)
_HEAD_LINE = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64})\t(refs/heads/[!-~]{1,255})")
_LOCAL_LINE = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64}) (refs/heads/[!-~]{1,255})")
_PREVIOUS_LINE = re.compile(
    rb"([0-9a-f]{40}|[0-9a-f]{64}) refs/brain/previous/(0|[1-9][0-9]{0,200})"
)
_SYNCED_LINE = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64}) refs/brain/synced\n")
_MERGE_BASE = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64})\n")
HEADS_PREFIX = "refs/heads/"
PREVIOUS_PREFIX = "refs/brain/previous/"
SYNCED_REF = "refs/brain/synced"


def negotiated_v2(trace: bytes) -> bool:
    """True if a ``data`` event of category ``transfer``, key ``negotiated-version`` and value
    ``"2"`` was written by the top-level process (a session id without ``/``)."""
    if type(trace) is not bytes or len(trace) > MAX_TRACE_BYTES:
        return False
    for line in trace.split(b"\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if type(event) is not dict:
            continue
        sid = event.get("sid")
        if (
            event.get("event") == "data"
            and event.get("category") == "transfer"
            and event.get("key") == "negotiated-version"
            and type(event.get("value")) is str
            and event.get("value") == "2"
            and type(sid) is str
            and sid
            and "/" not in sid
        ):
            return True
    return False


def version_of(output: bytes) -> tuple[int, int, int] | None:
    """(major, minor, patch) of ``git version`` output, or None when it is not exactly that."""
    match = _VERSION.fullmatch(output) if type(output) is bytes else None
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def version_ok(output: bytes) -> bool:
    found = version_of(output)
    return found is not None and found >= MIN_VERSION


def _lines(output: bytes) -> list[bytes]:
    if not output:
        return []
    if not output.endswith(b"\n"):
        raise MirrorFailed("git")
    return output[:-1].split(b"\n")


def remote_heads(output: bytes, branches: tuple[str, ...]) -> dict[str, str]:
    """``{branch: sha}`` for the requested branches the remote has. A line for any other ref
    (``ls-remote`` patterns match name tails) is skipped; more than :data:`MAX_BRANCHES` kept
    lines, a duplicate, or a line that is not ``<sha>\\t<refname>`` is ``MirrorFailed("git")``."""
    wanted = {HEADS_PREFIX + name: name for name in branches}
    found: dict[str, str] = {}
    for line in _lines(output):
        match = _HEAD_LINE.fullmatch(line)
        if match is None:
            raise MirrorFailed("git")
        refname = match.group(2).decode("ascii")
        name = wanted.get(refname)
        if name is None:
            continue
        if name in found or len(found) >= MAX_BRANCHES:
            raise MirrorFailed("git")
        found[name] = match.group(1).decode("ascii")
    return found


def local_heads(output: bytes) -> dict[str, str]:
    """``{branch: sha}`` of ``for-each-ref --format='%(objectname) %(refname)' refs/heads/``."""
    found: dict[str, str] = {}
    for line in _lines(output):
        match = _LOCAL_LINE.fullmatch(line)
        if match is None:
            raise MirrorFailed("git")
        sha = match.group(1).decode("ascii")
        name = match.group(2).decode("ascii")[len(HEADS_PREFIX) :]
        if not sha_ok(sha) or name in found:
            raise MirrorFailed("git")
        found[name] = sha
    return found


def previous_refs(output: bytes) -> dict[int, str]:
    """``{index: sha}`` of ``for-each-ref --format='%(objectname) %(refname)'
    refs/brain/previous/``; any other line, or a repeated index, is ``MirrorFailed("git")``."""
    found: dict[int, str] = {}
    for line in _lines(output):
        match = _PREVIOUS_LINE.fullmatch(line)
        if match is None:
            raise MirrorFailed("git")
        index = int(match.group(2))
        if index in found:
            raise MirrorFailed("git")
        found[index] = match.group(1).decode("ascii")
    return found


def synced_ref(output: bytes, over: bool) -> str | None:
    """The id of ``for-each-ref --format='%(objectname) %(refname)' refs/brain/synced``: None for
    no output, the id for exactly one ``<id> refs/brain/synced`` line; anything else (a second
    line, a ref below that name, a malformed id, output over its bound) is
    ``MirrorFailed("integrity")``."""
    if not over and output == b"":
        return None
    match = _SYNCED_LINE.fullmatch(output)
    if over or match is None:
        raise MirrorFailed("integrity")
    return match.group(1).decode("ascii")


def merge_base_related(status: int, output: bytes, over: bool) -> bool:
    """True for exit 0 with exactly one full id, False for exit 1 with no output; anything else
    (another status, other output, output over its bound) is ``MirrorFailed("git")``."""
    if not over and status == 0 and _MERGE_BASE.fullmatch(output) is not None:
        return True
    if not over and status == 1 and output == b"":
        return False
    raise MirrorFailed("git")


def no_loose_objects(output: bytes) -> bool:
    """``count-objects -v`` output reports exactly ``count: 0`` (and no loose object size)."""
    try:
        lines = _lines(output)
    except MirrorFailed:
        return False
    return b"count: 0" in lines and b"size: 0" in lines
