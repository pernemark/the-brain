"""One HTTP/1.1 connection that costs little before anybody has looked at its token
(``docs/work/M13-36.md``, second amendment of 2026-12-26).

uvicorn parses a connection on the event loop, everything of a read at once, and asyncio's read has
up to 256 KiB. That many bytes can be thousands of header lines or of chunks of one byte, which hold
the loop, and whoever waits for it, for a third of a second. :class:`ReadsOnDemand` bounds that:

- a read has at most :data:`READ_BYTES`;
- a head that is not complete yet has at most :data:`HEAD_BYTES` and :data:`HEAD_LINES`; what the
  last read brings comes on top. The bytes are a setting of the listener,
  ``h11_max_incomplete_event_size``, which its ``Config`` has to give;
- it reads up to :data:`UNASKED_BYTES` of a request unasked, and then only while the app waits for
  more. They are for a client that sends its head and a small body in two pieces: a connection that
  is closed on unread bytes is reset, and the refusal is lost with it.

It leans on these parts of uvicorn's protocol: ``cycle`` and its ``message_event``, which is set
while there is something that the app has not taken; ``flow.pause_reading``;
``send_400_response``; and that ``receive`` resumes the reading. Each has a test by what a client
sees, in ``tests/core/test_http_reads.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from uvicorn.protocols.http.h11_impl import H11Protocol

import brain.core.h11_patterns  # noqa: F401

READ_BYTES: Final = 2 * 1024
HEAD_BYTES: Final = 16 * 1024
HEAD_LINES: Final = 100
UNASKED_BYTES: Final = 8 * 1024


class ReadsOnDemand(H11Protocol, asyncio.BufferedProtocol):
    """uvicorn's protocol for one connection, with the bounds of this module."""

    def __init__(self, *args: Any, **uvicorns: Any) -> None:
        super().__init__(*args, **uvicorns)
        self._piece = bytearray(READ_BYTES)
        self._lines = 0
        self._unasked = 0

    def get_buffer(self, sizehint: int) -> bytearray:
        """asyncio reads into this buffer, and never more than it holds."""
        return self._piece

    def buffer_updated(self, nbytes: int) -> None:
        self.data_received(bytes(memoryview(self._piece)[:nbytes]))

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        if self.transport.is_closing():
            return
        if self.cycle is None:  # so all that came belongs to the head
            self._lines += data.count(b"\n")
            if self._lines > HEAD_LINES:
                self.send_400_response("Too many header lines.")
            return
        self._unasked += len(data)
        # A read that brought nothing for the app, half a chunk's head say, must not end the
        # reading: the app would wait for ever.
        if self._unasked >= UNASKED_BYTES and self.cycle.message_event.is_set():
            self.flow.pause_reading()
