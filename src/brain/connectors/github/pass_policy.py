"""The ``changes`` checkpoint grammar of the whole GitHub connector and its change keys
(``docs/work/M05-4.md`` decision 8, shared with M05-8). Pure: no I/O.

Written (decimals with no sign and no leading zero; SHAs 40 or 64 lower-case hex, ``-`` for None):

- ``v3:start``: a new pass;
- ``v3:repo:<id>``: the repository change of ``<id>`` is reported, its Git part and threads not;
- ``v3:git:<id>:<old>:<new>:<n>``: the first ``<n>`` entries of ``<id>``'s Git list for
  ``(old, new)`` are reported; ``<n>`` 0 (``docs/work/M05-11.md`` decision 2) is the list from its
  first entry, written right after the sync that gave ``(old, new)``; both SHAs ``-`` is
  malformed;
- ``v3:repo:<id>:full`` and ``v3:git:<id>:<old>:<new>:<n>:full`` (``docs/work/M05-17.md`` decision
  3): the same positions of a repository that comes back, whose Git list is the full one
  (``tree_listing.git_list``). No other form has a suffix;
- ``v3:thread:<id>:<number>``: the Git part of ``<id>`` is done, and its threads up to
  ``<number>`` are reported (0: none yet).

Read: ``None``, ``v1:start`` and ``v2:start`` as ``v3:start``; M05-3's ``v1:after:<id>`` and
M05-8's ``v2:after:<id>:<number>`` (every number, 0 included) as ``v3:repo:<id>``, so a
repository's Git part and threads are never skipped. Every other value, a malformed one included,
starts a pass. Nothing here raises.

A file or commit change key is chained (``docs/work/M05-12.md`` decision 1, amending M05-4
decision 8). Its base is ``gh1:`` and the SHA-256 hex digest of the canonical JSON (no
whitespace, ASCII) of ``[kind, external_id, source_revision or null, new head or null]``. The
reported key is ``gh2:`` and the same digest of ``[base, previous]``, where ``previous`` is the
item's last change key or null (``changes_pass.chain_keys``). So a replay of the same
``(old, new)`` over the same catalog state gives the same keys, and a branch returning to an
earlier head gives a new one, which the engine does not skip as a replay. ``previous`` is only
hashed: it may be in any of the engine's key forms and up to the key bound.

A repository or thread change key (:func:`repository_key`, ``docs/work/M05-16.md`` decision 1,
amending M05-3; ``docs/work/M05-17.md`` decision 1, amending M05-8) follows what the catalog holds
for the item, so an unchanged item stays a replay and a state that returns is read again, its
permissions included:

- the item is not known: the base key ``<external id>:<revision>``;
- it is live at the described revision: its last change key as it is, which is logged;
- anything else (another revision, deleted, no last key, or a last key with the core's reserved
  ``refused:`` prefix, which a connector may not report): ``gh2:`` chained as above.

Threads are only ever ``added``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from typing import Literal

from brain.connectors.github.principal_ids_policy import valid_id
from brain.core.connector_api import REFUSED_PREFIX, KnownItem

START = "v3:start"
KEY_PREFIX = "gh1:"
CHAINED_PREFIX = "gh2:"
Kind = Literal["start", "repo", "git", "thread"]
_DECIMAL = r"(0|[1-9][0-9]{0,18})"
_ID = r"([1-9][0-9]{0,18})"
_SHA = r"([0-9a-f]{40}|[0-9a-f]{64}|-)"
_STARTS = frozenset({START, "v1:start", "v2:start"})
_V1_AFTER = re.compile(rf"v1:after:{_ID}")
_V2_AFTER = re.compile(rf"v2:after:{_ID}:{_DECIMAL}")
FULL = ":full"
_FULL = f"({FULL})?"
_REPO = re.compile(rf"v3:repo:{_ID}{_FULL}")
_GIT = re.compile(rf"v3:git:{_ID}:{_SHA}:{_SHA}:{_DECIMAL}{_FULL}")
_THREAD = re.compile(rf"v3:thread:{_ID}:{_DECIMAL}")
MAX_DECIMAL = 2**63 - 1


@dataclass(frozen=True, repr=False)
class Position:
    """Where a pass resumes. ``repository_id`` is 0 for ``start``; ``old``, ``new`` and
    ``count`` belong to ``git``, ``number`` to ``thread``, ``full`` to ``repo`` and ``git``."""

    kind: Kind
    repository_id: int = 0
    old: str | None = None
    new: str | None = None
    count: int = 0
    number: int = 0
    full: bool = False

    def __repr__(self) -> str:
        return f"<Position {self.kind}>"


STARTED = Position("start")


def _sha(text: str) -> str | None:
    return None if text == "-" else text


def parse(value: object) -> Position:
    """The position ``value`` names (module docstring); :data:`STARTED` for any other value."""
    if value is None or type(value) is not str or value in _STARTS:
        return STARTED
    for pattern in (_V1_AFTER, _V2_AFTER):
        found = pattern.fullmatch(value)
        if found is not None:
            return _checked(Position("repo", int(found.group(1))))
    found = _REPO.fullmatch(value)
    if found is not None:
        return _checked(Position("repo", int(found.group(1)), full=found.group(2) is not None))
    found = _GIT.fullmatch(value)
    if found is not None:
        old, new = _sha(found.group(2)), _sha(found.group(3))
        if old is None and new is None:
            return STARTED
        full = found.group(5) is not None
        position = Position("git", int(found.group(1)), old, new, int(found.group(4)), full=full)
        return _checked(position)
    found = _THREAD.fullmatch(value)
    if found is not None:
        return _checked(Position("thread", int(found.group(1)), number=int(found.group(2))))
    return STARTED


def _checked(position: Position) -> Position:
    if not valid_id(position.repository_id):
        return STARTED
    if position.count > MAX_DECIMAL or position.number > MAX_DECIMAL:
        return STARTED
    return position


def repo_checkpoint(repository_id: int, *, full: bool = False) -> str:
    return f"v3:repo:{repository_id}{FULL if full else ''}"


def git_checkpoint(
    repository_id: int, old: str | None, new: str | None, count: int, *, full: bool = False
) -> str:
    if count < 0 or (old is None and new is None):
        raise ValueError("a Git checkpoint names a count and at least one head")
    return f"v3:git:{repository_id}:{old or '-'}:{new or '-'}:{count}{FULL if full else ''}"


def synced_checkpoint(
    repository_id: int, heads: tuple[str | None, str | None] | None, *, full: bool = False
) -> str:
    """Where a batch ends right after a sync of ``<id>`` (``docs/work/M05-11.md`` decision 1):
    its Git list from the first entry when the sync gave no marker (``heads``) and a head that is
    a SHA, else its threads from the first. ``full`` is that of the resume the sync started from."""
    if heads is None or heads == (None, None):
        return thread_checkpoint(repository_id, 0)
    return git_checkpoint(repository_id, heads[0], heads[1], 0, full=full)


def thread_checkpoint(repository_id: int, number: int) -> str:
    return f"v3:thread:{repository_id}:{number}"


def checkpoint_of(position: Position) -> str:
    """The checkpoint text that resumes at ``position``."""
    if position.kind == "repo":
        return repo_checkpoint(position.repository_id, full=position.full)
    if position.kind == "git":
        old, new, count = position.old, position.new, position.count
        return git_checkpoint(position.repository_id, old, new, count, full=position.full)
    if position.kind == "thread":
        return thread_checkpoint(position.repository_id, position.number)
    return START


def before_git_list(position: Position) -> bool:
    """``position`` is before the first entry of its repository's Git list: ``v3:repo:<id>``, or
    ``v3:git:<id>`` at count 0."""
    return position.kind == "repo" or (position.kind == "git" and position.count == 0)


def returned_checkpoint(checkpoint: str, known: KnownItem | None) -> str:
    """``checkpoint``, where a batch ends, with the ``:full`` suffix when it is before the Git list
    of a returned repository. ``known`` is what the batch's lookup held for that repository, None
    when the batch did not report it or the catalog does not know it (``docs/work/M05-17.md``
    decisions 2 and 3)."""
    position = parse(checkpoint)
    if known is None or not known.deleted or not before_git_list(position):
        return checkpoint
    return checkpoint_of(replace(position, full=True))


def _digest(prefix: str, value: list[str | None]) -> str:
    text = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    return prefix + hashlib.sha256(text.encode("ascii")).hexdigest()


def change_key(kind: str, external_id: str, revision: str | None, head: str | None) -> str:
    """The base key of a file or commit change (module docstring)."""
    return _digest(KEY_PREFIX, [kind, external_id, revision, head])


def chained_key(base: str, previous: str | None) -> str:
    """The reported key: ``base`` chained to the item's ``previous`` key (module docstring)."""
    return _digest(CHAINED_PREFIX, [base, previous])


def repository_key(base: str, revision: str | None, known: KnownItem | None) -> str:
    """The reported key of a repository or thread change with the base key ``base`` (module
    docstring).
    ``known`` is the catalog's entry of the item, None when it has none."""
    if known is None:
        return base
    last = known.change_key
    unchanged = not known.deleted and known.source_revision == revision
    if unchanged and last is not None and not last.startswith(REFUSED_PREFIX):
        return last
    return chained_key(base, last)
