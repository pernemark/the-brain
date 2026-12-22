"""Synthetic SQL for the SQL migration tests (spec D12): invented schemas and tables
(``app``, ``public``, ``orders``, ``customers``, ``order_lines``) only."""

from __future__ import annotations

import pytest

from brain.references import Parsed, ParseRefused, parse_sql

Row = tuple[str, str, int, int, str | None]


def parse(text: str) -> Parsed:
    return parse_sql(text.encode())


def rows(text: str) -> list[Row]:
    """(kind, target, first line, last line, qualifier) of each reference, in order."""
    return [
        (r.kind, r.target, r.anchor.first, r.anchor.last, r.qualifier)  # type: ignore[union-attr]
        for r in parse(text).references
    ]


def refused(data: object) -> str:
    with pytest.raises(ParseRefused) as caught:
        parse_sql(data)  # type: ignore[arg-type]
    assert str(caught.value) == "the document was refused"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    return caught.value.reason
