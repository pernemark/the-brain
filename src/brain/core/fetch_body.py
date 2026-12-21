"""Bounded reading and decoding of a response body (``docs/work/M04-1.md`` 8).

The body is read in chunks. The read stops as soon as the bytes read (still coded) or the bytes
decoded exceed the limit: never read or decoded in full first. A ``gzip`` or ``deflate`` body is
decoded incrementally with the decoder's own output cap (``decompress(data, max_length)``), so no
chunk expands past the limit in memory. A body shorter or longer than its ``Content-Length`` is
:class:`FetchFailed` (``protocol``); corrupt or truncated coded data is ``encoding``.
"""

from __future__ import annotations

import zlib
from collections.abc import AsyncIterator

from brain.core.connector_errors import FetchFailed, ResponseTooLarge

GZIP_WBITS = 16 + zlib.MAX_WBITS
ZLIB_WBITS = zlib.MAX_WBITS
RAW_WBITS = -zlib.MAX_WBITS


class Decoder:
    """Decodes one body (``identity``, ``gzip`` or ``deflate``) within ``limit`` output bytes."""

    def __init__(self, coding: str, limit: int) -> None:
        self.coding = coding
        self.limit = limit
        self.total = 0
        self.seen = 0
        self.head = b""
        self.inflater: zlib._Decompress | None = None
        if coding == "gzip":
            self.inflater = zlib.decompressobj(GZIP_WBITS)

    def _count(self, piece: bytes) -> bytes:
        self.total += len(piece)
        if self.total > self.limit:
            raise ResponseTooLarge()
        return piece

    def feed(self, data: bytes) -> bytes:
        self.seen += len(data)
        if self.coding == "identity":
            return self._count(data)
        if self.inflater is None:  # deflate: zlib-wrapped or raw, told by the first two bytes
            self.head += data
            if len(self.head) < 2:
                return b""
            first, second = self.head[0], self.head[1]
            wrapped = first & 0x0F == 8 and (first * 256 + second) % 31 == 0
            self.inflater = zlib.decompressobj(ZLIB_WBITS if wrapped else RAW_WBITS)
            data, self.head = self.head, b""
        return self._inflate(self.inflater, data)

    def _inflate(self, inflater: zlib._Decompress, data: bytes) -> bytes:
        out: list[bytes] = []
        pending = data
        failed = False
        while pending:
            if inflater.eof:
                failed = True  # data after the end of the stream
                break
            try:
                piece = inflater.decompress(pending, self.limit - self.total + 1)
            except zlib.error:
                failed = True
                break
            rest = inflater.unconsumed_tail
            if not piece and rest == pending:
                failed = True  # no progress: never loop
                break
            out.append(self._count(piece))
            pending = rest
        if failed or inflater.unused_data:
            raise FetchFailed("encoding")
        return b"".join(out)

    def finish(self) -> bytes:
        """Raise ``encoding`` for a truncated coded body; an empty body is empty content."""
        if self.coding == "identity" or self.seen == 0:
            return b""
        if self.inflater is None or not self.inflater.eof:
            raise FetchFailed("encoding")
        return b""


async def read_body(
    chunks: AsyncIterator[bytes], *, coding: str, limit: int, length: int | None
) -> bytes:
    """The decoded body, at most ``limit`` bytes, coded size checked against ``length``."""
    decoder = Decoder(coding, limit)
    parts: list[bytes] = []
    received = 0
    async for chunk in chunks:
        if type(chunk) is not bytes:
            raise FetchFailed("protocol")
        received += len(chunk)
        if length is not None and received > length:
            raise FetchFailed("protocol")
        if received > limit:
            raise ResponseTooLarge()
        parts.append(decoder.feed(chunk))
    if length is not None and received != length:
        raise FetchFailed("protocol")
    parts.append(decoder.finish())
    return b"".join(parts)
