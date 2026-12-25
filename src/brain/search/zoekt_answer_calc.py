"""What a Zoekt answer says, by exact types (``docs/work/M08-5.md`` decisions 6 and 7). Pure.

An answer that does not have the expected form is ``CodeIndexRejected`` as a whole, and one that
Zoekt cut short is ``CodeIndexUnavailable``: it would look complete. Besides the number of files
of a listed repository (``documents``), other counts, scores and statistics are not read. No
``repr`` here holds a path, a name or text.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice, zip_longest
from typing import Any, Final

from brain.extraction.anchors import MAX_LINE
from brain.search.code_results import CodeLines
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable

MAX_SNIPPET_CHARS: Final = 2000
MAX_CHUNKS_PER_FILE: Final = 5
SNIPPET_LEAD: Final = 200
# Zoekt keeps one of these as the content of a file it does not index. It is not the file's text.
_NOT_INDEXED: Final = frozenset(
    f"NOT-INDEXED: {reason}".encode()
    for reason in (
        "exceeds the maximum size limit",
        "contains too few trigrams",
        "contains binary content",
        "contains too many trigrams",
        "unknown skip reason",
    )
)


@dataclass(frozen=True, slots=True, repr=False)
class FileMatch:
    """One file Zoekt offers. It is unverified: nothing of it may be shown, logged or counted."""

    repository: str
    version: str
    name: str

    def __repr__(self) -> str:
        return "<FileMatch>"


def _field[T](found: object, name: str, kind: type[T]) -> T:
    value = found.get(name) if isinstance(found, dict) else None
    if type(value) is not kind:
        raise CodeIndexRejected
    return value


def _items(found: object, name: str) -> list[Any]:
    """The list ``name``; Zoekt writes an empty one as ``null``."""
    if isinstance(found, dict) and found.get(name) is None:
        return []
    return _field(found, name, list)


def _whole(answer: object, name: str) -> dict[str, Any]:
    """The part ``name`` of an answer that covers everything asked for. Zoekt says otherwise in
    these counters: shards that failed or still load, and what it left out at a limit or when its
    time was over."""
    found: dict[str, Any] = _field(answer, name, dict)
    for counter in ("Crashes", "FilesSkipped", "ShardsSkipped"):
        if counter in found and _field(found, counter, int) != 0:
            raise CodeIndexUnavailable
    return found


def _content(chunk: object) -> bytes:
    try:
        return base64.b64decode(_field(chunk, "Content", str), validate=True)
    except (binascii.Error, ValueError):  # the error may hold the content: not chained
        pass
    raise CodeIndexRejected


def _place(found: object, name: str) -> tuple[int, int]:
    """The line and byte offset of the location ``name``."""
    location = _field(found, name, dict)
    line, offset = _field(location, "LineNumber", int), _field(location, "ByteOffset", int)
    if not 1 <= line <= MAX_LINE or offset < 0:
        raise CodeIndexRejected
    return line, offset


def _lines(chunk: object, content: bytes) -> CodeLines:
    """The lines of a chunk, cut to the snippet bound around its first match."""
    line, offset = _place(chunk, "ContentStart")
    ranges = _items(chunk, "Ranges")
    matched = _place(ranges[0], "Start")[1] - offset if ranges else 0
    if not 0 <= matched <= len(content):
        raise CodeIndexRejected
    text = content.removesuffix(b"\n").decode("utf-8", "replace")
    if len(text) > MAX_SNIPPET_CHARS:
        before = len(content[:matched].decode("utf-8", "replace"))
        start = max(min(before - SNIPPET_LEAD, len(text) - MAX_SNIPPET_CHARS), 0)
        line += text.count("\n", 0, start)
        text = text[start : start + MAX_SNIPPET_CHARS]
    last = line + text.count("\n")
    if last > MAX_LINE:
        raise CodeIndexRejected
    return CodeLines(line, last, text)


def _files(answer: object) -> list[tuple[FileMatch, object]]:
    found = _items(_whole(answer, "Result"), "Files")
    keys = ("Repository", "Version", "FileName")
    return [(FileMatch(*(_field(file, key, str) for key in keys)), file) for file in found]


def file_matches(answer: object, budget: int) -> list[FileMatch]:
    """The first ``budget`` files of a search answer, in Zoekt's order."""
    return [match for match, _ in _files(answer)[:budget]]


def by_place(groups: Sequence[Sequence[FileMatch]], bound: int) -> list[FileMatch]:
    """At most ``bound`` of the files of ``groups``, taken by place: the first of every group, then
    the second of every group, and so on (M08-22 decision 3). No group is preferred; only a tie at
    the last place goes to the group that comes first."""
    rows = zip_longest(*groups)
    return [match for row in rows for match in row if match is not None][:bound]


def first_share(bound: int, groups: int, most: int, margin: int) -> int:
    """The files to ask each of ``groups`` for at first: ``margin`` times its even share of
    ``bound``, never more than ``most``, the files one request may give (M08-29 decision 1)."""
    return min(most, margin * -(-bound // max(groups, 1)))


def asked_again(
    sent: Sequence[int], kept: Sequence[int], asked: int, bound: int, most: int
) -> dict[int, int]:
    """The groups to ask once more, and for how many files, after each gave ``sent`` files of the
    ``asked`` ones and ``kept`` of them passed the check of the snapshot (M08-29 decision 1). A
    group is cut when it gave all that were asked and that was less than ``most``. It is asked
    again when ``by_place`` could take a place beyond the files it kept: fewer than ``bound`` files
    are there in all, or the last place taken comes after the first place the group lacks. The
    number is what can then be needed of it, and ``most`` if it lost files to the check."""
    cut = [group for group, files in enumerate(sent) if files >= asked and asked < most]
    if not cut:
        return {}
    # The places (row, group) that have a file, in the order in which ``by_place`` takes them.
    rows = range(max(kept))
    places = ((row, group) for row in rows for group, files in enumerate(kept) if row < files)
    last = next(islice(places, bound - 1, None), None)  # None: fewer files than the bound
    missing = bound - sum(kept)
    return {
        group: most if kept[group] < sent[group] else min(most, missing + kept[group])
        for group in cut
        if last is None or (kept[group], group) < last
    }


def matching_lines(answer: object, wanted: FileMatch) -> tuple[CodeLines, ...] | None:
    """The matching lines of ``wanted``: empty when only its path matched. ``None`` when the
    answer does not hold exactly that file at that version, or when only Zoekt's own text for an
    unindexed file matched."""
    for match, file in _files(answer):
        if match != wanted:
            continue
        lines: list[CodeLines] = []
        by_name = False
        for chunk in _items(file, "ChunkMatches"):
            content = _content(chunk)
            if _field(chunk, "FileName", bool):
                by_name = True
            elif content not in _NOT_INDEXED and len(lines) < MAX_CHUNKS_PER_FILE:
                lines.append(_lines(chunk, content))
        return tuple(lines) if lines or by_name else None
    return None


def documents(answer: object) -> dict[str, int]:
    """Of a list answer: the files each repository's matching shards hold, added up. Only the
    index job reads this: a count depends on files a caller may not see."""
    found: dict[str, int] = {}
    for entry in _items(_whole(answer, "List"), "Repos"):
        name = _field(_field(entry, "Repository", dict), "Name", str)
        count = _field(_field(entry, "Stats", dict), "Documents", int)
        if count < 0:
            raise CodeIndexRejected
        found[name] = found.get(name, 0) + count
    return found


def versions(answer: object) -> dict[str, frozenset[str]]:
    """Of a list answer: the snapshots each repository is served at. A shard whose branch is not
    named after its version was made before the branch named the snapshot, and is not served."""
    found: dict[str, frozenset[str]] = {}
    for entry in _items(_whole(answer, "List"), "Repos"):
        repository = _field(entry, "Repository", dict)
        name = _field(repository, "Name", str)
        branches = _items(repository, "Branches")
        named = ((_field(one, "Name", str), _field(one, "Version", str)) for one in branches)
        held = frozenset(version for branch, version in named if branch == version)
        found[name] = found.get(name, frozenset()) | held
    return found
