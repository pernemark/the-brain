"""Drafts of the largest size that a client may leave, for the tests of the bounds of M13-17.
Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any
from uuid import UUID

from brain.operations.draft_bounds import MAX_DRAFTS, MAX_SETTINGS_BYTES
from tests.operations.console_support import add, approve
from tests.operations.console_write_support import NOW, Bench
from tests.operations.support import AConn

FILE = "placed"
"""A credential file of the deployment, which sources that a person has approved use."""


def _nested(count: int) -> list[Any]:
    """Lists in lists, as deep as settings may be."""
    found = []
    for _ in range(count):
        inner: list[Any] = []
        for _ in range(28):
            inner = [inner]
        found.append(inner)
    return found


# Each gives a value of about ``count`` parts; what it takes in the database is measured.
KINDS: Mapping[str, Callable[[int], Any]] = MappingProxyType(
    {
        "zeros": lambda count: [0] * count,
        "objects": lambda count: [{}] * count,
        "texts": lambda count: [""] * count,
        "lists": lambda count: [[0]] * count,
        "keys": lambda count: {f"{number:x}": 0 for number in range(count)},
        "nested": _nested,
        "names": lambda count: {f"{number:x}_ref": f"n{number:x}" for number in range(count)},
    }
)


def filled(kind: str, count: int, pad: str = "") -> dict[str, Any]:
    return {"token_ref": FILE, "fill": KINDS[kind](count), "pad": pad}


async def stored_size(conn: AConn, config: object) -> int:
    cursor = await conn.execute("SELECT octet_length(%s::jsonb::text)", (json.dumps(config),))
    ((size,),) = await cursor.fetchall()
    return int(size)


async def largest(conn: AConn, kind: str, size: int = MAX_SETTINGS_BYTES) -> dict[str, Any]:
    """Settings of ``kind`` that are exactly ``size`` bytes as the database writes them."""
    low, high = 0, size
    while high - low > 1:  # the most parts that fit
        middle = (low + high) // 2
        if await stored_size(conn, filled(kind, middle)) <= size:
            low = middle
        else:
            high = middle
    left = size - await stored_size(conn, filled(kind, low))
    config = filled(kind, low, "x" * left)
    assert await stored_size(conn, config) == size
    return config


def long_name(number: int) -> str:
    """As long as a name may be."""
    return f"{number:04}".ljust(2048, "n")


async def fill_up(bench: Bench, config: dict[str, Any]) -> list[UUID]:
    """All that a client can leave: the most drafts of ``config``, and as many that a person has
    removed; two sources that a person has approved for the same file."""
    drafts = []
    text = json.dumps(config)
    for number in range(2 * MAX_DRAFTS):
        removed = number >= MAX_DRAFTS
        cursor = await bench.conn.execute(
            "INSERT INTO sources (connector_type, name, config, enabled, unconfirmed, removed_at) "
            "VALUES (%s, %s, %s, false, true, %s) RETURNING id",
            (bench.type, long_name(number), text, NOW if removed else None),
        )
        ((source_id,),) = await cursor.fetchall()
        if not removed:
            drafts.append(source_id)
    for number in range(2):
        used = {"token_ref": FILE, "url": f"https://{number}.invalid"}
        source_id = await add(bench.conn, f"used{number}", connector_type=bench.type, config=used)
        await approve(bench.conn, source_id, FILE)
    return drafts
