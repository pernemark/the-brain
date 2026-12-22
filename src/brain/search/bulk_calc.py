"""The actions of a bulk request and their encoding (``docs/work/M08-3.md`` 6). Pure: no I/O.

The same actions give byte-identical request bodies: sorted keys, fixed separators.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Final, Literal
from uuid import UUID

MAX_ACTIONS: Final = 500
MAX_BYTES: Final = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True, repr=False)
class Action:
    """``index`` a document, ``update`` some of its fields, or ``delete`` it."""

    verb: Literal["index", "update", "delete"]
    doc_id: str
    body: dict[str, Any] | None = None


def doc_id(asset_id: UUID, chunk: int) -> str:
    return f"{asset_id}:{chunk}"


def _line(value: object) -> bytes:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8") + b"\n"


def encode(index: str, action: Action) -> bytes:
    head = _line({action.verb: {"_index": index, "_id": action.doc_id}})
    if action.body is None:
        return head
    body = {"doc": action.body} if action.verb == "update" else action.body
    return head + _line(body)


def batches(index: str, actions: Iterable[Action]) -> Iterator[tuple[list[Action], bytes]]:
    """Request bodies of at most :data:`MAX_ACTIONS` actions and :data:`MAX_BYTES` bytes; an
    action larger than that goes alone."""
    held: list[Action] = []
    parts: list[bytes] = []
    size = 0
    for action in actions:
        encoded = encode(index, action)
        if held and (len(held) == MAX_ACTIONS or size + len(encoded) > MAX_BYTES):
            yield held, b"".join(parts)
            held, parts, size = [], [], 0
        held.append(action)
        parts.append(encoded)
        size += len(encoded)
    if held:
        yield held, b"".join(parts)
