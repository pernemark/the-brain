"""Pure rules of ``python -m brain.operations.gaps`` (M12-3 decisions 5, 6 and 9): folding reasons,
naming the gaps of extraction, indexing, code search (M08-31) and permissions (M12-50), and the
output. No I/O.

Names come from connectors and are untrusted (spec D11): the line form escapes every text with
``retire_calc.escape``, so none can start a line, add a field or move the cursor.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from brain.core.catalog.gap_counts import OTHER, CollectionGaps, ReasonCount, SourceGaps, Unreadable
from brain.operations.retire_calc import escape, iso_utc

MAX_REASONS: Final = 50  # for each collection and state
STATES: Final = ("discovered", "indexed", "stale", "denied", "skipped", "failed")

NOT_EXTRACTED: Final = "not_extracted"
NO_EXTRACTOR: Final = "no_extractor"
EXTRACTION_FAILED: Final = "extraction_failed"
NOT_INDEXED: Final = "not_indexed"
INDEX_INCOMPLETE: Final = "index_incomplete"
PAGES_WITHOUT_TEXT: Final = "pages_without_text"
PERMISSION_UNKNOWN: Final = "permission_unknown"
PERMISSION_ERROR: Final = "permission_error"
PERMISSION_MISSING: Final = "permission_missing"
CODE_NOT_INDEXED: Final = "code_not_indexed"
# Its codes. What the last code index job saw, and what the newest manifest of the repository holds.
NOT_SERVED: Final = "not_served"  # the indexer took the archive, and Zoekt does not serve it
WAITING: Final = "waiting"  # an archive given by an earlier job was not taken yet
LEFT_OUT: Final = "left_out"  # the newest archive does not hold the file at this revision
NO_ARCHIVE: Final = "no_archive"  # the repository has none
KINDS: Final = (
    NOT_EXTRACTED,
    NO_EXTRACTOR,
    EXTRACTION_FAILED,
    NOT_INDEXED,
    INDEX_INCOMPLETE,
    PAGES_WITHOUT_TEXT,
)

Fields = dict[str, Any]


@dataclass(frozen=True)
class FetchedGroup:
    """Items whose current revision was fetched, and what became of that revision."""

    outcome: str | None  # of the extraction; None: not extracted
    failure: str | None  # the code of a failed extraction
    entry_is_current: bool  # the index holds this revision
    incomplete: str | None  # why the index holds only part of it
    items: int
    textless: bool = False  # the record counts pages from which no text was read


@dataclass(frozen=True)
class CodeGroup:
    """Files that code search does not have, for one reason."""

    code: str
    items: int


def fold_reasons(found: Iterable[ReasonCount]) -> list[ReasonCount]:
    """By state, the :data:`MAX_REASONS` most frequent reasons first, then ``other`` with the
    rest. The sum for each state does not change."""
    by_state: dict[str, Counter[str]] = {}
    for each in found:
        by_state.setdefault(each.state, Counter())[each.reason] += each.items
    folded: list[ReasonCount] = []
    for state in sorted(by_state, key=STATES.index):
        tally = by_state[state]
        rest = tally.pop(OTHER, 0)
        ordered = sorted(tally.items(), key=lambda item: (-item[1], item[0]))
        rest += sum(items for _, items in ordered[MAX_REASONS:])
        folded += [ReasonCount(state, reason, items) for reason, items in ordered[:MAX_REASONS]]
        if rest:
            folded.append(ReasonCount(state, OTHER, rest))
    return folded


def _kinds(group: FetchedGroup, retired: bool) -> Iterable[tuple[str, str | None]]:
    if group.outcome is None:
        yield NOT_EXTRACTED, None
    elif group.outcome == "no_extractor":
        yield NO_EXTRACTOR, None
    elif group.outcome == "failed":
        yield EXTRACTION_FAILED, group.failure
    # The items of a retired collection leave the index on purpose.
    if not group.entry_is_current and not retired:
        yield NOT_INDEXED, None
    if group.incomplete is not None:
        yield INDEX_INCOMPLETE, group.incomplete
    if group.textless:
        yield PAGES_WITHOUT_TEXT, None


def gaps(groups: Iterable[FetchedGroup], *, retired: bool) -> list[tuple[str, str | None, int]]:
    """``(kind, code, items)`` in the order of :data:`KINDS`, the most frequent code first. An
    item can be in several kinds."""
    tally: Counter[tuple[str, str | None]] = Counter()
    for group in groups:
        for key in _kinds(group, retired):
            tally[key] += group.items
    listed = [(kind, code, items) for (kind, code), items in tally.items()]
    return sorted(listed, key=lambda gap: (KINDS.index(gap[0]), -gap[2], gap[1] or ""))


def code_gaps(groups: Iterable[CodeGroup], *, retired: bool) -> list[tuple[str, str, int]]:
    """``(kind, code, items)``, the most frequent code first. A retired collection has none: its
    items leave the index on purpose."""
    listed = [(CODE_NOT_INDEXED, group.code, group.items) for group in groups if not retired]
    return sorted(listed, key=lambda gap: (-gap[2], gap[1]))


def permission_gaps(found: Unreadable, *, retired: bool) -> list[tuple[str, None, int]]:
    """``(kind, None, items)`` for each count that is not zero. A retired collection has none:
    nobody sees its items, whatever their permissions."""
    counted = (
        (PERMISSION_UNKNOWN, found.unknown),
        (PERMISSION_ERROR, found.error),
        (PERMISSION_MISSING, found.missing),
    )
    return [(kind, None, items) for kind, items in counted if items and not retired]


def collection_fields(
    found: CollectionGaps, groups: Iterable[FetchedGroup], code: Iterable[CodeGroup]
) -> Fields:
    counts = found.counts
    return {
        "external_id": found.external_id,
        "name": found.name,
        "retired": counts.retired,
        **{state: getattr(counts, state) for state in STATES},
        "total": counts.total,
        "without_state": counts.total - counts.states_sum,
        "reasons": [
            {"state": each.state, "reason": each.reason, "items": each.items}
            for each in fold_reasons(found.reasons)
        ],
        "gaps": [
            {"kind": kind, "code": code, "items": items}
            for kind, code, items in (
                *gaps(groups, retired=counts.retired),
                *code_gaps(code, retired=counts.retired),
                *permission_gaps(found.unreadable, retired=counts.retired),
            )
        ],
    }


def has_gap(collection: Mapping[str, Any]) -> bool:
    """Whether an item is in any state but ``indexed`` or in none, extraction or indexing left
    something out, or permissions could not be read."""
    return collection["indexed"] != collection["total"] or bool(collection["gaps"])


def source_fields(
    name: str,
    state: str,
    found: SourceGaps,
    collections: Sequence[Fields],
    *,
    only_gaps: bool,
    last_sync_error: str | None,
    last_reconcile_error: str | None,
) -> Fields:
    """The two errors are the class names of the latest sync and reconcile; None: no failure."""
    last = found.last_pass
    return {
        "name": name,
        "state": state,
        "last_pass": None if last is None else iso_utc(last.finished_at),
        "partial": None if last is None else last.partial,
        "last_sync_error": last_sync_error,
        "last_reconcile_error": last_reconcile_error,
        "collections": [each for each in collections if has_gap(each) or not only_gaps],
    }


def _shown(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    return escape(str(value))


def _line(fields: Mapping[str, object]) -> str:
    return "\t".join(f"{key}: {_shown(value)}" for key, value in fields.items())


def _collection_lines(fields: Fields) -> list[str]:
    shown = {key: value for key, value in fields.items() if key not in ("reasons", "gaps")}
    shown = {"collection": shown.pop("external_id"), **shown}
    return [
        _line(shown),
        *(
            _line({"reason": each["reason"], "state": each["state"], "items": each["items"]})
            for each in fields["reasons"]
        ),
        *(
            _line({"gap": each["kind"], "code": each["code"], "items": each["items"]})
            for each in fields["gaps"]
        ),
    ]


_SOURCE_KEYS: Final = (
    "state",
    "last_pass",
    "partial",
    "last_sync_error",
    "last_reconcile_error",
)


def text_lines(sources: Sequence[Fields]) -> list[str]:
    """One block per source, an empty line between two. A collection is one line, its fields
    separated by TAB (which no escaped text holds), then one line per reason and per gap."""
    found: list[str] = []
    for source in sources:
        if found:
            found.append("")
        found += [
            _line({"source": source["name"]}),
            *(_line({key: source[key]}) for key in _SOURCE_KEYS),
        ]
        for collection in source["collections"]:
            found += _collection_lines(collection)
    return found
