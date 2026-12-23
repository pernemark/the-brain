"""Time and memory of ``parse_sql`` at the bounds (M09-6 criterion 3). Synthetic documents."""

from __future__ import annotations

import contextlib
import time
import tracemalloc
from collections.abc import Callable

import pytest

from brain.references import MAX_SQL_BYTES, MAX_SQL_STATEMENTS, ParseRefused, parse_sql

SECONDS = 5.0
PEAK_BYTES = 160 * 1024 * 1024


def _in_list() -> bytes:
    # 29 990 values: 59 986 tokens, just under the token bound
    return ("SELECT 1 WHERE a IN (" + ",".join(["1"] * 29_990) + ")").encode()


DOCUMENTS: dict[str, Callable[[], bytes]] = {
    "semicolons": lambda: b";" * MAX_SQL_BYTES,
    "in_list": _in_list,
    "short_tables": lambda: b"CREATE TABLE t (a int);\n" * MAX_SQL_STATEMENTS,
    "open_dollar_quote": lambda: b"$$" + b"a" * (MAX_SQL_BYTES - 2),
}


def _run(data: bytes) -> None:
    with contextlib.suppress(ParseRefused):
        parse_sql(data)


def test_the_documents_are_at_the_bounds() -> None:
    assert len(DOCUMENTS["semicolons"]()) == MAX_SQL_BYTES
    assert len(DOCUMENTS["open_dollar_quote"]()) == MAX_SQL_BYTES
    assert len(DOCUMENTS["in_list"]()) < MAX_SQL_BYTES
    assert len(DOCUMENTS["short_tables"]()) < MAX_SQL_BYTES


@pytest.mark.parametrize("name", sorted(DOCUMENTS))
def test_time_at_the_bounds(name: str) -> None:
    data = DOCUMENTS[name]()
    start = time.perf_counter()
    _run(data)
    assert time.perf_counter() - start < SECONDS


@pytest.mark.parametrize("name", sorted(DOCUMENTS))
def test_peak_memory_at_the_bounds(name: str) -> None:
    data = DOCUMENTS[name]()
    tracemalloc.start()
    try:
        _run(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < PEAK_BYTES
