"""The walk over a share: order, cursor, bounds and listing errors (``docs/work/M04-6.md``
criteria 5, 7 and 9, decision 9).

Depth-first, each directory's children sorted by their escaped segment in code-point order, so
the order is the lexicographic order of segment tuples. With a ``cursor`` (the segments of the last
visited entry) every entry at or before it is skipped, and only directories that lead past it are
entered. A directory is entered only when it is on the root's volume (else ``other_filesystem``),
at most :data:`MAX_DEPTH` levels below the root (else ``too_deep``), readable (else
``unreadable_directory``) and of at most ``backend.MAX_DIRECTORY_ENTRIES`` entries (else
``directory_too_large``); such a directory is yielded with that reason and nothing below it. An
entry whose path would exceed :data:`MAX_PATH_CHARS` is not visited, nor anything below it, and is
counted in :class:`WalkStats`.

Listing errors (decision 9): any error listing the root is "root unavailable"; a directory that
vanishes or stops being a directory between its listing and its use is omitted; any other error
fails the whole call (a partial listing never reaches reconcile as complete).

``WalkStats.incomplete`` (``docs/work/M04-24.md`` decision 2) is set as soon as the walk notices
that it may have missed entries: a directory too large, unreadable or gone when it is listed,
whether or not the cursor lets it be yielded, and a segment of the cursor that its directory no
longer lists, or no longer as a directory (what lay below it after the cursor is not visited).
``too_deep`` and ``other_filesystem`` do not set it.

``WalkStats.partial`` (``docs/work/M12-44.md`` decisions 1 and 2) answers another question: were
entries left out whose number is not known? It is set by a directory too large or too deep, a path
too long, and a segment before the last one of the cursor that is gone or no directory any more
(also between its listing and its use). An unreadable directory, another file system, and the
cursor's last segment being gone do not set it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass

from brain.connectors.files import names_policy, scan_calc
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    ShareBackend,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.errors import ListingFailed, RootUnavailable

MAX_DEPTH = 64
MAX_PATH_CHARS = 3968
_GONE = "vanished"


@dataclass(frozen=True)
class Visit:
    """One entry the walk reached: raw names and escaped segments from the root, the ``ctime_ns``
    of every directory between it and the root, and the reason a directory was not entered."""

    entry: Entry
    raw: tuple[str, ...]
    segments: tuple[str, ...]
    ancestor_ctimes: tuple[int, ...]
    reason: str | None = None


@dataclass
class WalkStats:
    too_long: int = 0
    incomplete: bool = False  # something may have been missed (see the module docstring)
    partial: bool = False  # entries of an unknown number were left out (see there)


async def _list(
    backend: ShareBackend, raw: tuple[str, ...]
) -> tuple[str | None, tuple[Entry, ...]]:
    """(None, entries), or (a reason or the vanished marker, ()); ``ListingFailed`` otherwise."""
    outcome: str | None = None
    try:
        return None, await backend.list_directory(raw)
    except Unreadable:
        outcome = scan_calc.UNREADABLE_DIRECTORY
    except TooLarge:
        outcome = scan_calc.DIRECTORY_TOO_LARGE
    except Vanished:
        outcome = _GONE
    except BackendFailure:
        outcome = None
    if outcome is None:
        raise ListingFailed
    return outcome, ()


async def _enter(
    backend: ShareBackend, raw: tuple[str, ...], entry: Entry, stats: WalkStats
) -> tuple[str | None, tuple[Entry, ...]]:
    if not entry.same_volume:
        return scan_calc.OTHER_FILESYSTEM, ()
    if len(raw) > MAX_DEPTH:
        stats.partial = True
        return scan_calc.TOO_DEEP, ()
    refused, entries = await _list(backend, raw)
    if refused is not None:
        stats.incomplete = True
    if refused == scan_calc.DIRECTORY_TOO_LARGE:
        stats.partial = True
    return refused, entries


async def _children(
    backend: ShareBackend,
    parent: Visit | None,
    entries: tuple[Entry, ...],
    cursor: tuple[str, ...],
    stats: WalkStats,
) -> AsyncGenerator[Visit]:
    raw = parent.raw if parent else ()
    segments = parent.segments if parent else ()
    ctimes = (*parent.ancestor_ctimes, parent.entry.ctime_ns) if parent else ()
    base = len("/".join(segments)) + 1 if segments else 0
    listed = sorted((names_policy.encode(e.name), e) for e in entries)
    if len(cursor) > len(segments) and cursor[: len(segments)] == segments:
        entered = len(cursor) > len(segments) + 1
        if not any(
            segment == cursor[len(segments)] and (entry.kind == "directory" or not entered)
            for segment, entry in listed
        ):
            stats.incomplete = True  # the place the walk resumes at is gone
            stats.partial = stats.partial or entered  # a directory on the way: it may have moved
    for segment, entry in listed:
        if base + len(segment) > MAX_PATH_CHARS:
            stats.too_long += 1
            stats.partial = True
            continue
        child = Visit(entry, (*raw, entry.name), (*segments, segment), ctimes)
        after = child.segments > cursor
        if entry.kind != "directory":
            if after:
                yield child
            continue
        if not after and cursor[: len(child.segments)] != child.segments:
            continue  # wholly before the cursor
        reason, listing = await _enter(backend, child.raw, entry, stats)
        if reason == _GONE:
            on_the_way = len(cursor) > len(child.segments) and not after
            stats.partial = stats.partial or on_the_way
            continue
        if after:
            yield Visit(entry, child.raw, child.segments, ctimes, reason)
        if reason is None:
            async for visit in _children(backend, child, listing, cursor, stats):
                yield visit


async def walk(
    backend: ShareBackend, cursor: tuple[str, ...], stats: WalkStats
) -> AsyncGenerator[Visit]:
    """Every entry after ``cursor``, in walk order."""
    failed = False
    try:
        entries = await backend.list_directory(())
    except BackendError:
        failed = True
    if failed:
        raise RootUnavailable
    async for visit in _children(backend, None, entries, cursor, stats):
        yield visit
