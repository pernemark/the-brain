"""The unrelated-history check of ``MirrorStore.sync(..., require_related=True)`` (M05-9 5).

Only a ``require_related`` sync calls this module; a default sync never reads, writes or deletes
``refs/brain/previous/*``. Under the mirror's lock:

- :func:`read_previous` reads ``refs/brain/previous/<index>`` (one bounded ``for-each-ref``), and
  :func:`previous_heads` joins them with the key's branch heads into ``P``: sorted, no duplicates,
  at most :data:`MAX_PREVIOUS_HEADS` ids, else ``MirrorFailed("too_many")``.
- :func:`check_related` runs after the quarantine's checks and before ``install``: every requested
  branch whose new head is set and differs from its head before the sync must share a merge base
  with at least one id of ``P``. One ``git merge-base --end-of-options <new> <P...>`` per such
  branch, so at most ``MAX_BRANCHES`` (16) processes, each under the process time-out: the worst
  case is 16 times that time-out, under the lock. Exit 1 without output is
  ``MirrorFailed("unrelated")``; an answer that is neither related nor unrelated is
  ``MirrorFailed("git")``, never related. An empty ``P`` (a first sync, a sync after ``remove``,
  a key emptied by a default sync) is not checked.
- :func:`previous_lines` keeps ``P`` across an emptied key in the sync's one ``update-ref``
  transaction: a transaction that deletes the key's last heads makes ``refs/brain/previous/*``
  exactly those heads at indices ``0..k-1`` (``update`` an existing index, ``create`` a new one,
  ``delete`` one at ``k`` or above; never two commands on one ref), and one that creates a head
  deletes them, as the check has passed against them.

What it does not stop: a history built on a known previous head (a fork) shares a merge base and
passes, and a key with no previous heads is checked against nothing. The check binds a key's
history to its past, not to a repository.
"""

from __future__ import annotations

from pathlib import Path

from brain.core.connector_errors import MirrorFailed
from brain.core.git_context import Context
from brain.core.git_trace_policy import PREVIOUS_PREFIX, merge_base_related, previous_refs

MAX_PREVIOUS_HEADS = 1000
MERGE_BASE_BYTES = 4096


async def read_previous(context: Context, git_dir: Path) -> dict[int, str]:
    """``{index: sha}`` of the key's ``refs/brain/previous/*``."""
    args = ("for-each-ref", "--format=%(objectname) %(refname)", PREVIOUS_PREFIX)
    result = await context.local(git_dir, args)
    if result.stdout_over:
        raise MirrorFailed("too_many")
    return previous_refs(result.stdout)


def previous_heads(old: dict[str, str], previous: dict[int, str]) -> tuple[str, ...]:
    """``P``: the key's branch heads and previous heads, sorted, without duplicates."""
    found = tuple(sorted(set(old.values()) | set(previous.values())))
    if len(found) > MAX_PREVIOUS_HEADS:
        raise MirrorFailed("too_many")
    return found


async def check_related(
    context: Context,
    git_dir: Path,
    old: dict[str, str],
    new: dict[str, str],
    names: tuple[str, ...],
    known: tuple[str, ...],
) -> None:
    """Each changed requested branch shares history with ``known``, else ``unrelated``."""
    if not known:
        return
    for name in names:
        after = new.get(name)
        if after is None or after == old.get(name):
            continue
        args = ("merge-base", "--end-of-options", after, *known)
        result = await context.local(git_dir, args, stdout_limit=MERGE_BASE_BYTES, ok=True)
        if not merge_base_related(result.status, result.stdout, result.stdout_over):
            raise MirrorFailed("unrelated")


def previous_lines(
    old: dict[str, str], new: dict[str, str], names: tuple[str, ...], previous: dict[int, str]
) -> list[str]:
    """The ``update-ref --stdin`` commands for ``refs/brain/previous/*`` of one sync."""
    after = {name: sha for name, sha in old.items() if name not in names}
    after.update({name: new[name] for name in names if name in new})
    if after:
        if any(name in new and name not in old for name in names):
            return [f"delete {PREVIOUS_PREFIX}{i} {sha}" for i, sha in sorted(previous.items())]
        return []
    if not old:
        return []
    deleted = sorted(set(old.values()))
    lines: list[str] = []
    for index, sha in enumerate(deleted):
        before = previous.get(index)
        if before is None:
            lines.append(f"create {PREVIOUS_PREFIX}{index} {sha}")
        elif before != sha:
            lines.append(f"update {PREVIOUS_PREFIX}{index} {sha} {before}")
    for index, before in sorted(previous.items()):
        if index >= len(deleted):
            lines.append(f"delete {PREVIOUS_PREFIX}{index} {before}")
    return lines
