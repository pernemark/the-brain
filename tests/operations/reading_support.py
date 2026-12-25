"""Counts the settings of sources that reach the platform from the database (M13-28 criterion 6).

A source of these tests has settings with a key ``mark``, a name of its own. :class:`Readings` wraps
the connections of a console and notes the mark and the size of every settings that a statement
gives back, as text or parsed. Synthetic data only."""

from __future__ import annotations

import gc
import json
import re
from encodings import punycode
from typing import Any
from uuid import UUID

import pytest

from tests.operations.console_support import ActiveConnections, add
from tests.operations.support import AConn

LARGEST = 65_536  # bytes of the settings of a source that a client may add (M13-17)
_MARK = re.compile(r'"mark": "([\w-]+)"')


class _Cursor:
    def __init__(self, inner: Any, readings: Readings) -> None:
        self._inner, self._readings = inner, readings

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def fetchone(self) -> Any:
        row = await self._inner.fetchone()
        self._readings.note([] if row is None else [row])
        return row

    async def fetchall(self) -> Any:
        rows = await self._inner.fetchall()
        self._readings.note(rows)
        return rows


class _Connection:
    def __init__(self, inner: AConn, readings: Readings) -> None:
        self._inner, self._readings = inner, readings

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        self._readings.statements.append(str(query))
        return _Cursor(await self._inner.execute(query, params), self._readings)


class Readings:
    """``seen``: the mark and the size of each settings that was read. ``connections`` is the
    factory to build a console with."""

    def __init__(self, url: str) -> None:
        self.seen: list[tuple[str, int]] = []
        self.statements: list[str] = []
        self.connections = ActiveConnections(url, wrap=lambda conn: _Connection(conn, self))

    def note(self, rows: list[Any]) -> None:
        for cell in (cell for row in rows for cell in row):
            text = json.dumps(cell) if isinstance(cell, dict) else cell
            found = _MARK.search(text) if isinstance(text, str) else None
            if found is not None:
                self.seen.append((found[1], len(text.encode())))

    def clear(self) -> None:
        self.seen.clear()
        self.statements.clear()

    @property
    def marks(self) -> list[str]:
        return sorted(mark for mark, _ in self.seen)


def parsed_now() -> int:
    """How many parsed settings with a mark the process holds at this moment. Those have a list
    in them: the collector does not track a dictionary of plain values."""
    return sum(1 for each in gc.get_objects() if type(each) is dict and "mark" in each)


async def add_large(
    conn: AConn, name: str, size: int = LARGEST, *, ref: str | None = None, **more: Any
) -> UUID:
    """A source whose settings are exactly ``size`` bytes as the database writes them: a list of
    zeros, the text that takes the most memory once it is parsed."""
    start: dict[str, Any] = {"mark": name, "fill": ""}
    if ref is not None:
        start["token_ref"] = ref
    source_id = await add(conn, name, config={**start, "zeros": [0]}, **more)
    left = size - await size_of(conn, source_id)
    zeros = 1 + left // 3
    config = {**start, "zeros": [0] * zeros, "fill": "x" * (left % 3)}
    await conn.execute(
        "UPDATE sources SET config = %s WHERE id = %s", (json.dumps(config), source_id)
    )
    assert await size_of(conn, source_id) == size
    return source_id


async def size_of(conn: AConn, source_id: UUID) -> int:
    cursor = await conn.execute(
        "SELECT octet_length(config::text) FROM sources WHERE id = %s", (source_id,)
    )
    row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


def codec_lengths(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of each label that the ``idna`` codec gives to punycode from now on. The time of
    punycode grows with the square of it."""
    lengths: list[int] = []
    encode = punycode.punycode_encode

    def counting(text: str) -> bytes:
        lengths.append(len(text))
        return encode(text)

    monkeypatch.setattr(punycode, "punycode_encode", counting)
    return lengths
