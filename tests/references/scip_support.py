"""A minimal protocol buffer writer for synthetic SCIP indexes (M09-7). Test-side only.

Every index in the tests is invented here (spec D12): a made-up Java project under
``org.example``, never the output of an indexer. The field numbers are the public SCIP ones.
"""

from __future__ import annotations

DEFINITION = 0x1
IMPORT = 0x2
WRITE_ACCESS = 0x4
READ_ACCESS = 0x8
PKG = "semanticdb maven maven/org.example/demo-"


def varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def tag(field: int, wire: int) -> bytes:
    return varint(field << 3 | wire)


def length_delimited(field: int, payload: bytes) -> bytes:
    return tag(field, 2) + varint(len(payload)) + payload


def number(field: int, value: int) -> bytes:
    return tag(field, 0) + varint(value)


def occurrence(
    values: tuple[int, ...],
    symbol: bytes | str | None,
    roles: int = 0,
    *,
    packed: bool = True,
    extra: bytes = b"",
) -> bytes:
    if packed:
        body = length_delimited(1, b"".join(varint(v) for v in values)) if values else b""
    else:
        body = b"".join(number(1, v) for v in values)
    if symbol is not None:
        body += length_delimited(2, symbol.encode() if isinstance(symbol, str) else symbol)
    if roles:
        body += number(3, roles)
    return body + extra


def document(path: bytes | str | None, occurrences: list[bytes], extra: bytes = b"") -> bytes:
    body = b""
    if path is not None:
        body += length_delimited(1, path.encode() if isinstance(path, str) else path)
    for item in occurrences:
        body += length_delimited(2, item)
    return length_delimited(2, body + extra)


def index(documents: list[bytes], extra: bytes = b"") -> bytes:
    return b"".join(documents) + extra


def noise() -> bytes:
    """Unknown fields of every accepted wire type: varint, 64-bit, length-delimited, 32-bit."""
    return (
        number(15, 300)
        + tag(14, 1)
        + b"\x01" * 8
        + length_delimited(13, b"\x08\x96\x01 skipped, never decoded")
        + tag(12, 5)
        + b"\x02" * 4
    )
