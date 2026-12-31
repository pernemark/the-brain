"""The name of the history of a mirror's branch, as a rule over its refs (pure; no I/O).

``docs/work/M12-108.md``. ``refs/brain/history/<name>`` with 32 hex digits as ``<name>`` is kept
for as long as every head that was synced under it is still in the branch. The ref names the head
it was last confirmed for (``docs/work/M12-114.md``): each sync that keeps the name moves it with
``refs/brain/synced``, and where the two differ, as after a worker of an earlier release that
moves ``synced`` alone, there is no name. The refs read here are
``refs/brain/synced``, the head the last one-branch sync installed, and those below
:data:`HISTORY_PREFIX`; ``git_history`` reads them and ``git_sync`` writes them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from brain.core.connector_errors import MirrorFailed
from brain.core.git_trace_policy import SYNCED_REF

HISTORY_PREFIX = "refs/brain/history/"
_LINE = re.compile(
    rb"([0-9a-f]{40}|[0-9a-f]{64}) (commit|tree|blob|tag) "
    rb"(refs/brain/synced|refs/brain/history/[!-~]+)"
)
_NAME = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, repr=False)
class BrainRefs:
    """``synced``: the id and type ``refs/brain/synced`` names, or None without it.
    ``history``: every ref below :data:`HISTORY_PREFIX` as (refname, id, type)."""

    synced: tuple[str, str] | None
    history: tuple[tuple[str, str, str], ...]

    def __repr__(self) -> str:
        return "<BrainRefs>"

    @property
    def synced_sha(self) -> str | None:
        return None if self.synced is None else self.synced[0]


def brain_refs(output: bytes, over: bool) -> BrainRefs:
    """``for-each-ref --format='%(objectname) %(objecttype) %(refname)'`` of the two names. Any
    other line (also a ref below ``refs/brain/synced``), a line without its newline or output
    over its bound is ``MirrorFailed("integrity")``."""
    if over or (output and not output.endswith(b"\n")):
        raise MirrorFailed("integrity")
    synced: tuple[str, str] | None = None
    history: list[tuple[str, str, str]] = []
    for line in output.split(b"\n")[:-1]:
        match = _LINE.fullmatch(line)
        if match is None:
            raise MirrorFailed("integrity")
        sha, kind, ref = (group.decode("ascii") for group in match.groups())
        if ref != SYNCED_REF:
            history.append((ref, sha, kind))
        elif synced is None:
            synced = (sha, kind)
        else:
            raise MirrorFailed("integrity")
    return BrainRefs(synced, tuple(history))


def current_name(refs: BrainRefs) -> str | None:
    """The one well-formed name: exactly one ref, 32 hex digits, naming a commit. Else None."""
    if len(refs.history) != 1:
        return None
    ((ref, _, kind),) = refs.history
    name = ref.removeprefix(HISTORY_PREFIX)
    return name if kind == "commit" and _NAME.fullmatch(name) else None


def name_for(refs: BrainRefs, head: str) -> str | None:
    """:func:`current_name`, only if ``head`` is the commit that ``refs/brain/synced`` names and
    that the name's own ref names."""
    name = current_name(refs)
    if name is None or refs.synced != (head, "commit") or refs.history[0][1] != head:
        return None
    return name


def history_lines(
    refs: BrainRefs, after: str | None, keep: bool, fresh: str
) -> tuple[list[str], list[str]]:
    """The ``update-ref --stdin`` commands of one sync: those to put first in the transaction
    and those to put last. ``after`` is the head that will be synced (None: none, so no name),
    ``keep`` whether the present name stays, ``fresh`` the name for when it does not.

    Git's files backend moves one ref file after another: all creations and updates in the order
    given, and only then the deletions. With the new name first, every state between has either
    the old refs, or two names (no name for a reader), or the new refs. A name that stays is moved
    with its former value; between it and ``synced`` the two differ, which is no name."""
    if keep and after is not None:
        ((ref, sha, _),) = refs.history
        return ([] if sha == after else [f"update {ref} {after} {sha}"]), []
    first = [] if after is None else [f"create {HISTORY_PREFIX}{fresh} {after}"]
    return first, [f"delete {ref} {sha}" for ref, sha, _ in refs.history]
