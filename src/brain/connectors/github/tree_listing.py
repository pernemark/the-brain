"""File and commit items of one mirror at checked heads (``docs/work/M05-4.md`` decisions 4, 5
and 8; the window as ``docs/work/M05-10.md`` decision 3 amends it).

Every revision and key comes from SHAs a passing check gave (this call's own sync, or a ``v3:git:``
checkpoint written after one): ``tree(new)``, ``changes(old, new)`` filtered against ``tree(new)``,
and the first-parent chain from ``new`` read with one ``Mirror.log``. ``old`` only selects which
entries of ``tree(new)`` are reported.

- Entries: a ``blob`` with a usable id is ``available`` at ``git:<blob sha>``; a symlink is
  ``skipped`` (``symlink``) and a submodule ``skipped`` (``submodule``), and neither is read; an
  unusable path or an id over the bound is ``skipped`` under its ``file-sha256`` id. Skipped
  entries carry ``git:<entry sha>``.
- Links (``docs/work/M05-26.md`` decision 1): every entry with an id of its own has its link at the
  listed head, as ``fetch`` gives it there, and a submodule the link of that commit; an entry under
  a ``file-sha256`` id has none. So the link of an unchanged file moves with the head, also after
  the history was rewritten.
- The window: the head and its first parents, at most :data:`COMMIT_WINDOW` commits, read with
  one ``Mirror.log(new, limit=COMMIT_WINDOW)`` and cut before the first commit equal to ``stop``
  (all of it when ``stop`` is None or not in the chain); second parents of merges are not items.
  ``log`` never returns a shorter window: a broken chain is ``MirrorFailed``, and output over the
  store's listing bound is ``MirrorFailed("too_many")``, the ``too_many`` marker in
  ``git_items``. Commits are never read one by one here.
- The Git list for ``(old, new)``: ``deleted`` for every entry of ``tree(old)`` when ``new`` is
  None; nothing when ``old == new``; ``added`` for every available file of ``tree(new)`` when
  ``old`` is None or not a commit of the mirror; otherwise every path ``changes(old, new)`` names
  (both sides of a rename) is ``added`` when ``tree(new)`` has an available file there, not
  reported when ``tree(new)`` holds an entry there under a ``file-sha256`` id (never fetched, so
  never ``deleted`` while ``discover`` lists it: the M05-13 amendment), and ``deleted``
  otherwise. Files are sorted by raw path bytes, then ``added`` for each commit of
  the window from ``new`` back to (not including) ``old``, oldest first.
- The full Git list (``full``, ``docs/work/M05-17.md`` decision 4; ``new`` not None): the same with
  every other available file of ``tree(new)`` ``added`` too and the window not cut at ``old``, also
  when ``old == new``. ``old`` still counts: the files the diff deletes are ``deleted``.
"""

from __future__ import annotations

import asyncio

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.git_target_policy import GitTarget
from brain.connectors.github.pass_policy import change_key
from brain.core.connector_api import (
    Change,
    CommitInfo,
    DiscoveredItem,
    ItemRef,
    Mirror,
    TreeEntry,
)

COMMIT_WINDOW = 100
BUILT_PER_TURN = 1000  # items built before the event loop gets a turn (M05-26 decision 7)
SYMLINK = "symlink"
SUBMODULE = "submodule"


def collection(found: GitTarget) -> str:
    return f"repo/{found.repository_id}"


def _skip_reason(entry: TreeEntry, reason: str | None) -> str | None:
    if entry.kind == "symlink":
        return SYMLINK
    if entry.kind == "submodule":
        return SUBMODULE
    return reason


def _listed_link(found: GitTarget, entry: TreeEntry, head: str) -> str:
    if entry.kind == "submodule":
        return paths.commit_link(found.origin, found.full, head)
    return paths.file_link(found.origin, found.full, head, entry.path)


def file_listing(found: GitTarget, entry: TreeEntry, head: str) -> DiscoveredItem:
    """The discovered item of one entry of the tree of ``head`` (module docstring)."""
    external_id, id_reason = paths.file_item(found.repository_id, entry.path)
    if id_reason is None:
        path = paths.file_path(found.full, entry.path)
    else:
        path = paths.digest_path(found.full, entry.path)
    reason = _skip_reason(entry, id_reason)
    ref = ItemRef(external_id, path, paths.revision(entry.sha))
    link = None if id_reason is not None else _listed_link(found, entry, head)
    if reason is None:
        return DiscoveredItem(ref, collection(found), "available", canonical_url=link)
    return DiscoveredItem(ref, collection(found), "skipped", reason, canonical_url=link)


def available(found: GitTarget, entry: TreeEntry | None) -> bool:
    if entry is None or entry.kind != "blob":
        return False
    return paths.file_item(found.repository_id, entry.path)[1] is None


async def window(mirror: Mirror, new: str, stop: str | None = None) -> list[CommitInfo]:
    """The head ``new`` and its first parents, newest first, at most :data:`COMMIT_WINDOW`,
    ending before ``stop`` (one ``log`` call)."""
    found: list[CommitInfo] = []
    for info in await mirror.log(new, limit=COMMIT_WINDOW):
        if info.sha == stop:
            break
        found.append(info)
    return found


def commit_listing(found: GitTarget, info: CommitInfo) -> DiscoveredItem:
    ref = ItemRef(
        paths.commit_id(found.repository_id, info.sha),
        paths.commit_path(found.full, info.sha),
        paths.revision(info.sha),
    )
    return DiscoveredItem(ref, collection(found), "available")


async def discovered(mirror: Mirror, found: GitTarget, new: str) -> list[DiscoveredItem]:
    """Every file and commit item at the checked head ``new``."""
    entries = sorted(await mirror.tree(new), key=lambda entry: entry.path)
    items: list[DiscoveredItem] = []
    for start in range(0, len(entries), BUILT_PER_TURN):
        await asyncio.sleep(0)
        items += [file_listing(found, e, new) for e in entries[start : start + BUILT_PER_TURN]]
    commits = await window(mirror, new)
    await asyncio.sleep(0)
    items += [commit_listing(found, info) for info in commits]
    return items


def _added(found: GitTarget, entry: TreeEntry, new: str) -> Change:
    external_id = paths.file_id(found.repository_id, entry.path)
    revision = paths.revision(entry.sha)
    return Change(
        kind="added",
        external_id=external_id,
        change_key=change_key("added", external_id, revision, new),
        path=paths.file_path(found.full, entry.path),
        source_revision=revision,
        title=paths.file_title(entry.path),
        collection_id=collection(found),
    )


def _deleted(found: GitTarget, path: bytes, new: str | None) -> Change:
    external_id = paths.file_item(found.repository_id, path)[0]
    return Change(
        kind="deleted",
        external_id=external_id,
        change_key=change_key("deleted", external_id, None, new),
        collection_id=collection(found),
    )


def _commit(found: GitTarget, info: CommitInfo, new: str) -> Change:
    external_id = paths.commit_id(found.repository_id, info.sha)
    revision = paths.revision(info.sha)
    return Change(
        kind="added",
        external_id=external_id,
        change_key=change_key("added", external_id, revision, new),
        path=paths.commit_path(found.full, info.sha),
        source_revision=revision,
        title=paths.commit_title(info.message, info.sha),
        collection_id=collection(found),
    )


async def _files(
    mirror: Mirror, found: GitTarget, old: str | None, new: str, full: bool
) -> list[Change]:
    tree = {entry.path: entry for entry in await mirror.tree(new)}
    touched: set[bytes] = set()
    if old is None or full:
        touched.update(path for path, entry in tree.items() if available(found, entry))
    if old is not None and old != new:
        for change in await mirror.changes(old, new):
            touched.update(path for path in (change.old_path, change.new_path) if path is not None)
    listed: list[Change] = []
    for path in sorted(touched):
        entry = tree.get(path)
        if available(found, entry):
            assert entry is not None  # for the type checker: available() checked it
            listed.append(_added(found, entry, new))
        elif entry is not None and paths.file_item(found.repository_id, path)[1] is not None:
            continue  # a file-sha256 item the head still holds (M05-13 decision 3)
        elif old is not None:
            listed.append(_deleted(found, path, new))
    return listed


async def git_list(
    mirror: Mirror, found: GitTarget, old: str | None, new: str | None, *, full: bool = False
) -> list[Change]:
    """The Git list of ``found`` for ``(old, new)``, the full one with ``full`` (module
    docstring)."""
    if new is None:
        if old is None or not await mirror.has_commit(old):
            return []
        entries = sorted(await mirror.tree(old), key=lambda entry: entry.path)
        return [_deleted(found, entry.path, None) for entry in entries]
    if old == new and not full:
        return []
    if old is not None and not await mirror.has_commit(old):
        old = None
    listed = await _files(mirror, found, old, new, full)
    commits = await window(mirror, new, None if full else old)
    listed += [_commit(found, info, new) for info in reversed(commits)]
    return listed
