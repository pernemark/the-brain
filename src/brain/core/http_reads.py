"""One HTTP/1.1 connection that costs little before anybody has looked at its token
(``docs/work/M13-36.md``, second amendment of 2026-12-26, and ``docs/work/M12-98.md``), and how
many wait to be taken in (:data:`BACKLOG`, ``docs/work/M12-109.md``).

uvicorn parses a connection on the event loop, everything of a read at once, and asyncio's read has
up to 256 KiB. That many bytes can be thousands of header lines or of chunks of one byte, which hold
the loop, and whoever waits for it, for a third of a second. :class:`ReadsOnDemand` bounds that,
for each request of a connection anew:

- a read has at most :data:`READ_BYTES`;
- a head, or trailers, that are not complete yet have at most :data:`HEAD_LINES`, and as many bytes
  as the listener says (``h11_max_incomplete_event_size``, which its ``Config`` has to give). What
  the last read brings comes on top;
- it reads up to :data:`UNASKED_BYTES` of a request unasked, and then only while the app waits for
  more. They are for a client that sends its head and a small body in two pieces: a connection that
  is closed on unread bytes is reset, and the refusal is lost with it;
- a body in chunks costs by the chunk. After a read with more than :data:`HEAD_LINES` lines of one
  nothing more is read unasked, and its connection carries no further request: else the rest of it
  would be parsed after the answer.

**An answer that is under way is not cut off** by what comes behind its request, when the connection
ends with it: such bytes are read and dropped, so the server still hears that the client has left.
Once the app has taken the body, only the end of the answer bounds how many: they cost no memory.

It leans on these parts of uvicorn's protocol: ``cycle`` with ``more_body``, ``keep_alive``,
``response_started``, ``response_complete`` and ``message_event``, which is set while there is
something that the app has not taken; that each request makes its cycle in ``handle_events``, also
one that was read while the one before it was being answered; ``flow.pause_reading``; that
``send_400_response`` is called for whatever h11 refuses; and that ``receive`` resumes the reading.
Of h11 it asks for ``trailing_data``, what has come and is not used yet. Each has a test by what a
client sees, in ``tests/core/test_http_reads.py`` and ``test_http_reads_again.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from uvicorn.protocols.http.h11_impl import H11Protocol

import brain.core.h11_patterns  # noqa: F401

READ_BYTES: Final = 2 * 1024
HEAD_BYTES: Final = 16 * 1024
"""For the port of the operator MCP server, whose clients have short heads."""
LONG_HEAD_BYTES: Final = 32 * 1024
"""For every other listener: the longest search has a head of 16 KB, and a proxy adds to it."""
HEAD_LINES: Final = 100
UNASKED_BYTES: Final = 8 * 1024
BACKLOG: Final = 64
"""The connections that the system holds until the process takes them, and as many are taken in one
round of the event loop (``docs/work/M12-109.md``). With uvicorn's 2048 clients that open a
connection and leave at once stop the server, its health routes included. With 16 some of 60
clients that come at once would wait a second, until their systems try again. The port of the
operator MCP server has a number of its own (``brain.worker.console_listeners``)."""


class ReadsOnDemand(H11Protocol, asyncio.BufferedProtocol):
    """uvicorn's protocol for one connection, with the bounds of this module."""

    def __init__(self, *args: Any, **uvicorns: Any) -> None:
        super().__init__(*args, **uvicorns)
        self._piece = bytearray(READ_BYTES)
        self._unasked = 0
        self._chunked = False

    def get_buffer(self, sizehint: int) -> bytearray:
        """asyncio reads into this buffer, and never more than it holds."""
        return self._piece

    def buffer_updated(self, nbytes: int) -> None:
        self.data_received(bytes(memoryview(self._piece)[:nbytes]))

    def data_received(self, data: bytes) -> None:
        if not self._has_its_last_request():
            super().data_received(data)
        cycle = self.cycle
        if self.transport.is_closing() or cycle is None or cycle.response_complete:
            return  # nobody would resume the reading once the answer is complete
        self._unasked += len(data)
        tiny = self._chunked and data.count(b"\n") > HEAD_LINES
        # A read that brought nothing for the app, half a chunk's head say, must not end the
        # reading: the app would wait for ever.
        if (tiny or self._unasked >= UNASKED_BYTES) and cycle.message_event.is_set():
            self.flow.pause_reading()

    def _has_its_last_request(self) -> bool:
        """The whole of it, so nothing that comes now is for anybody."""
        cycle = self.cycle
        return cycle is not None and not cycle.keep_alive and not cycle.more_body

    def handle_events(self) -> None:
        """For each read, and at the end of an answer for what was read meanwhile."""
        before = self.cycle
        super().handle_events()
        if self.transport.is_closing():
            return
        cycle = self.cycle
        if cycle is not before:
            self._unasked = 0
            names = [name for name, _ in cycle.scope["headers"]]
            self._chunked = cycle.more_body and b"transfer-encoding" in names
            if self._chunked:
                cycle.keep_alive = False
        # Data of a body are used at once, so what is left is a head or trailers under way. Not so
        # while a whole request is being answered: then it can be the next one, with its body.
        if cycle is None or cycle.response_complete or cycle.more_body:
            left, _ = self.conn.trailing_data
            if left.count(b"\n") > HEAD_LINES:
                self.send_400_response("Too many header lines.")

    def send_400_response(self, msg: str) -> None:
        """For what h11 refuses, and this class. h11 allows one answer to a request, and raises
        for a second."""
        cycle = self.cycle
        if cycle is not None and not cycle.response_complete:
            if not cycle.more_body:  # not its fault: it is answered, and the connection ends
                cycle.keep_alive = False
                return
            if cycle.response_started:
                self.transport.close()
                return
        super().send_400_response(msg)


LISTENER: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "http": ReadsOnDemand,  # by its class: "auto" takes another parser if one is installed
        "ws": "none",  # an upgrade would hand the connection to a protocol without these bounds
        "h11_max_incomplete_event_size": LONG_HEAD_BYTES,
        "backlog": BACKLOG,
    }
)
"""uvicorn's options that every listener of the platform has."""
