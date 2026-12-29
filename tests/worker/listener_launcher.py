"""A test-only entry for each listener (M12-98, M12-109): ``python -m
tests.worker.listener_launcher <module> <file>`` runs ``module`` as ``python -m`` does, and writes
one line of JSON to ``file`` for each read that uvicorn's protocol is given, for each request,
before its app begins, for each call that makes a socket listen, and for the connections that were
taken in within one round of the event loop. The app begins when the server reads no more by itself,
so what was read unasked is counted and not timed. A request for ``HOLD`` holds the event loop
until ``<file>.go`` is there."""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import socket
import sys
import time
from typing import Any

from uvicorn.protocols.http.h11_impl import H11Protocol, RequestResponseCycle

STILL = 50
"""So many rounds of the event loop without a read, 2 ms each, are the end of the reading."""
HOLD = "/hold"
HELD_SECONDS = 60.0


def install(notes: int, go: str) -> None:
    taken: dict[int, int] = {}
    batch = [0]
    listen = socket.socket.listen
    made, received, run = (
        H11Protocol.connection_made,
        H11Protocol.data_received,
        RequestResponseCycle.run_asgi,
    )

    def note(**fields: Any) -> None:
        os.write(notes, json.dumps(fields).encode() + b"\n")

    def taken_in() -> None:
        note(taken_in=batch[0])
        batch[0] = 0

    def connection_made(self: Any, transport: Any) -> None:
        taken[id(self)] = 0
        if not batch[0]:
            self.loop.call_soon(taken_in)  # the next round: all of this one are counted by then
        batch[0] += 1
        made(self, transport)

    def listening(self: socket.socket, *args: int) -> None:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            note(port=self.getsockname()[1], backlog=args[0] if args else None)
        listen(self, *args)

    def data_received(self: Any, data: bytes) -> None:
        taken[id(self)] += len(data)
        note(read=len(data), taken=taken[id(self)])
        received(self, data)

    async def run_asgi(self: Any, app: Any) -> None:
        connection = id(self.on_response.__self__)
        still, last = 0, -1
        while still < STILL:
            await asyncio.sleep(0.002)
            still, last = (still + 1 if taken[connection] == last else 0), taken[connection]
        note(app=self.scope["path"], taken=last)
        if self.scope["path"] == HOLD:
            note(held=True)
            deadline = time.monotonic() + HELD_SECONDS
            while not os.path.exists(go) and time.monotonic() < deadline:
                time.sleep(0.01)
        await run(self, app)

    H11Protocol.connection_made = connection_made  # type: ignore[method-assign]
    H11Protocol.data_received = data_received  # type: ignore[method-assign]
    RequestResponseCycle.run_asgi = run_asgi  # type: ignore[method-assign]
    socket.socket.listen = listening  # type: ignore[method-assign,assignment]


if __name__ == "__main__":
    module, file = sys.argv[1:]
    install(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), f"{file}.go")
    sys.argv = [module]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
