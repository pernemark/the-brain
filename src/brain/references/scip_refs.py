"""``parse_scip``: definitions and references from the bytes of one SCIP index (M09-7).

The index is untrusted input (spec D11): see ``scip_wire`` for the bounds. Nothing is run, no
file is read, and a refused index raises :class:`ParseRefused` with fixed text. Each occurrence
becomes a ``scip_definition`` (role bit ``0x1``) or a ``scip_reference`` whose target is
``scip:`` and the symbol as the index has it, anchored to the lines of its range (spec D4, D10).
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

from brain.core.exact_types import is_exactly
from brain.extraction import LineAnchor
from brain.references.errors import InvalidReference, ParseRefused
from brain.references.reference import (
    MAX_REFERENCES,
    Parsed,
    Reference,
    check_dropped,
)
from brain.references.repo_path_policy import join_repo_path, valid_repo_path
from brain.references.scip_symbol_calc import MAX_SYMBOL_BYTES, classify_symbol, line_span
from brain.references.scip_wire import (
    MAX_SCIP_BYTES,
    MAX_SCIP_DOCUMENTS,
    MAX_SCIP_OCCURRENCES,
    IndexReader,
    Occurrence,
)

__all__ = [
    "MAX_SCIP_BYTES",
    "MAX_SCIP_DOCUMENTS",
    "MAX_SCIP_OCCURRENCES",
    "ScipIndex",
    "parse_scip",
]
_DEFINITION = 0x1


@dataclass(frozen=True, slots=True)
class ScipIndex:
    """One ``Parsed`` per distinct document path, in the order each path first occurs;
    ``dropped`` counts the documents refused, per reason (as ``Parsed.dropped``)."""

    documents: tuple[tuple[str, Parsed], ...]
    dropped: tuple[tuple[str, int], ...] = ()

    def __post_init__(self) -> None:
        if type(self.documents) is not tuple or type(self.dropped) is not tuple:
            raise InvalidReference("index result is not valid")
        seen: set[str] = set()
        for pair in self.documents:
            if type(pair) is not tuple or len(pair) != 2:
                raise InvalidReference("index documents are not valid")
            path, parsed = pair
            if not is_exactly(path, str) or path in seen or not is_exactly(parsed, Parsed):
                raise InvalidReference("index documents are not valid")
            seen.add(path)
        check_dropped(self.dropped)


class _Document:
    def __init__(self) -> None:
        self.references: dict[Reference, None] = {}
        self.dropped: dict[str, int] = {}
        self.truncated = False

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def add(self, data: bytes, occurrence: Occurrence) -> None:
        span = occurrence.symbol
        if span is None or span[0] == span[1]:
            return self.drop("symbol")
        if span[1] - span[0] > MAX_SYMBOL_BYTES:
            return self.drop("too_long")
        symbol, reason = classify_symbol(data[span[0] : span[1]])
        if symbol is None:
            return self.drop(reason or "symbol")
        lines = line_span(occurrence.range)
        if lines is None:
            return self.drop("range")
        kind = "scip_definition" if occurrence.roles & _DEFINITION else "scip_reference"
        reference = Reference(kind, "scip:" + symbol, LineAnchor(*lines))
        if reference in self.references:
            return None
        if len(self.references) >= MAX_REFERENCES:
            self.truncated = True
            return None
        self.references[reference] = None
        return None

    def result(self) -> Parsed:
        return Parsed(tuple(self.references), tuple(sorted(self.dropped.items())), self.truncated)


def _document_path(raw: bytes, base: str) -> str | None:
    try:
        relative = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if relative == "":
        return None
    return join_repo_path(posixpath.join(base, "_"), relative)


def parse_scip(data: bytes, *, base: str = "") -> ScipIndex:
    """Definitions and references of one SCIP index, per document (M09-7).

    ``base`` is the repository-relative directory of the indexed project (``""`` for the
    root); a bad one raises :class:`InvalidReference`. Refuses with :class:`ParseRefused`, and
    never raises another exception type, a value that is not ``bytes``, one over
    ``MAX_SCIP_BYTES`` and an index that is not well-formed protocol buffer data or has too
    many documents or occurrences.
    """
    if not is_exactly(base, str) or (base != "" and not valid_repo_path(base)):
        raise InvalidReference("base is not valid")
    if type(data) is not bytes or len(data) > MAX_SCIP_BYTES:
        raise ParseRefused("too_large")
    documents: dict[str, _Document] = {}
    refused = 0
    reader = IndexReader(data)
    for path_span, occurrences in reader.documents_of():
        path = (
            None if path_span is None else _document_path(data[path_span[0] : path_span[1]], base)
        )
        document = None if path is None else documents.setdefault(path, _Document())
        for occurrence in occurrences:
            if document is not None:
                document.add(data, occurrence)
        if document is None:
            refused += 1
    dropped = (("path", refused),) if refused else ()
    return ScipIndex(tuple((path, doc.result()) for path, doc in documents.items()), dropped)
