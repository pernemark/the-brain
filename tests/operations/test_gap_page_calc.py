"""How many rows are a page, pure (``docs/work/M13-20.md`` decision 5). No service."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from brain.operations import gap_page_calc
from brain.operations.gap_page_calc import GapPage, Place, SourceRows, fitting, left, shown
from brain.operations.retire_calc import as_json


def number(value: int) -> UUID:
    return UUID(int=value)


def source(at: int, *collections: int | None, name: str = "s") -> SourceRows:
    rows = [(None if each is None else number(each), {"n": each}) for each in collections]
    return SourceRows(number(at), {"name": name}, rows)


def paged(limit: int, *sources: SourceRows) -> tuple[list[tuple[int, list[Any]]], str | None]:
    made = GapPage(limit)
    for each in sources:
        made.add(each)
        if made.full:
            break
    found = made.fields()
    shown_rows = [
        (UUID(each["id"]).int, [row["n"] for row in each["collections"]])
        for each in found["sources"]
    ]
    return shown_rows, found["next"]


def test_a_source_without_a_collection_is_one_row() -> None:
    sources = (source(1), source(2, None, 5, 7), source(3), source(4, 8))
    assert paged(6, *sources) == ([(1, []), (2, [None, 5, 7]), (3, []), (4, [8])], None)
    assert paged(5, *sources)[1] == shown(Place(number(3), whole=True))
    assert paged(4, *sources) == ([(1, []), (2, [None, 5, 7])], f"{number(2)}.{number(7)}")
    assert paged(2, *sources) == ([(1, []), (2, [None])], f"{number(2)}.none")
    assert paged(1, *sources) == ([(1, [])], str(number(1)))
    assert paged(1) == ([], None)


def test_what_follows_a_place_in_its_source() -> None:
    whole = source(2, None, 5, 7)
    for after, rows in ((None, [5, 7]), (5, [7]), (6, [7]), (7, []), (1, [5, 7])):
        place = Place(number(2), None if after is None else number(after))
        assert [row[1]["n"] for row in left(whole, place).rows] == rows
    assert "s" not in repr(whole).replace("<SourceRows ", "")


@pytest.mark.parametrize("text", ["a", "\u00e9", "\u202e\n", "\U0001f600"])
@pytest.mark.parametrize("bound", range(60, 400, 7))
def test_a_page_is_never_larger_than_the_bound_and_never_smaller_than_need_be(
    monkeypatch: pytest.MonkeyPatch, text: str, bound: int
) -> None:
    monkeypatch.setattr(gap_page_calc, "MAX_BYTES", bound)
    rows = [text * length for length in (3, 1, 4, 1, 5, 9, 2, 6)]

    def answer(count: int) -> int:
        more = count < len(rows)
        return len(as_json({"rows": rows[:count], "next": rows[count - 1] if more else None}))

    head = len(as_json({"rows": [], "next": None}))
    count = fitting(rows, limit=8, head=head, follows=lambda row: row)
    assert count == 1 or answer(count) <= bound
    if count < len(rows):  # by at most the few bytes that are counted twice
        assert answer(count + 1) > bound - 16 - len(json.dumps(rows[count]))


@pytest.mark.parametrize("bound", range(150, 700, 23))
def test_a_page_of_the_gaps_is_never_larger_than_the_bound(
    monkeypatch: pytest.MonkeyPatch, bound: int
) -> None:
    monkeypatch.setattr(gap_page_calc, "MAX_BYTES", bound)
    sources = [source(1, name="\u00e9"), source(2, None, 5, 7), source(3, 9, name="n" * 40)]
    made = GapPage(500)
    for each in sources:
        made.add(each)
        if made.full:
            break
    found = made.fields()
    rows = sum(len(each["collections"]) or 1 for each in found["sources"])
    assert rows == 1 or len(as_json(found)) <= bound
    assert rows >= 1
    assert (found["next"] is None) == (rows == 5)


def test_the_bound() -> None:
    assert gap_page_calc.MAX_BYTES == 256 * 1024
