"""The reads and the one question behind the name of a mirror's history (``docs/work/M12-108.md``).

The rules are in ``git_history_policy``; ``git_sync`` writes the refs in its transaction and
``Mirror.history`` reads the name.
"""

from __future__ import annotations

import contextlib
import secrets
from pathlib import Path

from brain.core.connector_errors import FetchFailed, MirrorFailed
from brain.core.git_context import Context
from brain.core.git_history_policy import (
    HISTORY_PREFIX,
    BrainRefs,
    brain_refs,
    current_name,
    history_lines,
    name_for,
)
from brain.core.git_trace_policy import SYNCED_REF

REFS_BYTES = 64 * 1024
ANSWER_BYTES = 4096


async def read(context: Context, git_dir: Path) -> BrainRefs:
    """``refs/brain/synced`` and ``refs/brain/history/*`` in one ``for-each-ref``."""
    form = "--format=%(objectname) %(objecttype) %(refname)"
    args = ("for-each-ref", form, SYNCED_REF, HISTORY_PREFIX)
    result = await context.local(git_dir, args, stdout_limit=REFS_BYTES)
    return brain_refs(result.stdout, result.stdout_over)


async def of_head(context: Context, git_dir: Path, head: str) -> str | None:
    """The name that belongs to ``head``, or None.

    Reads take no lock and Git does not list refs as of one moment: a listing that meets a sync
    can pair the old head with the new name. So the refs are read twice, and only two equal
    readings count."""
    first = await read(context, git_dir)
    name = name_for(first, head)
    if name is None or await read(context, git_dir) != first:
        return None
    return name


async def keeps_name(context: Context, quarantine: Path, refs: BrainRefs, after: str) -> bool:
    """Whether the present name goes on to ``after``: there is one, and the synced head is
    ``after`` or an ancestor of it. Asked in the quarantine, before anything is installed."""
    if current_name(refs) is None or refs.synced is None or refs.synced[1] != "commit":
        return False
    before = refs.synced[0]
    return before == after or await _is_ancestor(context, quarantine, before, after)


async def _is_ancestor(context: Context, git_dir: Path, older: str, newer: str) -> bool:
    """Exit 0 is yes and 1 is no. Anything else, a time-out included, is ``MirrorFailed``."""
    args = ("merge-base", "--is-ancestor", "--end-of-options", older, newer)
    result = None
    with contextlib.suppress(FetchFailed):  # its time-out
        result = await context.local(git_dir, args, stdout_limit=ANSWER_BYTES, ok=True)
    if result is None or result.stdout_over or result.stdout or result.status not in (0, 1):
        raise MirrorFailed("git")
    return result.status == 0


def lines(refs: BrainRefs, after: str | None, keep: bool) -> tuple[list[str], list[str]]:
    """:func:`history_lines` with a random new name: a name once used never comes back."""
    return history_lines(refs, after, keep, secrets.token_hex(16))
