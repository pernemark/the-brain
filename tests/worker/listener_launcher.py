"""A test-only entry for each listener (M12-98): ``python -m tests.worker.listener_launcher <module>
<file>`` runs ``module`` as ``python -m`` does, and writes one line of JSON to ``file`` for each
read that uvicorn's protocol is given and for each request, before its app begins. The app begins
when the server reads no more by itself, so what was read unasked is counted and not timed."""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import sys
from typing import Any

from uvicorn.protocols.http.h11_impl import H11Protocol, RequestResponseCycle

STILL = 50
"""So many rounds of the event loop without a read, 2 ms each, are the end of the reading."""


def install(notes: int) -> None:
    taken: dict[int, int] = {}
    made, received, run = (
        H11Protocol.connection_made,
        H11Protocol.data_received,
        RequestResponseCycle.run_asgi,
    )

    def note(**fields: Any) -> None:
        os.write(notes, json.dumps(fields).encode() + b"\n")

    def connection_made(self: Any, transport: Any) -> None:
        taken[id(self)] = 0
        made(self, transport)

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
        await run(self, app)

    H11Protocol.connection_made = connection_made  # type: ignore[method-assign]
    H11Protocol.data_received = data_received  # type: ignore[method-assign]
    RequestResponseCycle.run_asgi = run_asgi  # type: ignore[method-assign]


if __name__ == "__main__":
    module, file = sys.argv[1:]
    install(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    sys.argv = [module]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
