"""Helpers for the references tests. All fixtures are synthetic (spec D12): reserved example
hosts and invented names only."""

from __future__ import annotations

from brain.extraction import Document, Element, LineAnchor
from brain.references import Parsed, parse_document

LINE = LineAnchor(1, 1)


def doc_of(text: str) -> Document:
    return Document("lines", (Element("text", LINE, None, text),))


def parse_text(text: str, keys: frozenset[str] = frozenset()) -> Parsed:
    return parse_document(doc_of(text), project_keys=keys)


def targets(text: str, keys: frozenset[str] = frozenset()) -> list[str]:
    return [ref.target for ref in parse_text(text, keys).references]
