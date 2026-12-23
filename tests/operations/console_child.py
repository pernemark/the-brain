"""A console app in a process of its own, for the shutdown tests: real uvicorn, and a directory
whose listing (or, with ``block``, whose rename) never returns. Reads its settings from stdin,
prints the port and a synthetic token, then ``blocked`` when a request has entered that call."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import uvicorn

from brain.operations import console_reads
from tests.operations.console_support import build_console
from tests.operations.support import CountingConnections


def main() -> None:
    given = json.loads(sys.stdin.readline())
    name = given.get("block", "listdir")
    real = getattr(os, name)

    def blocking(*args: Any, **kwargs: Any) -> Any:
        if kwargs or isinstance(args[0], int):  # on an open directory
            print("blocked", flush=True)
            threading.Event().wait()  # for ever, as on a dead mount
        return real(*args, **kwargs)

    setattr(os, name, blocking)
    console_reads.directory_timeout_seconds = 1.0
    console = build_console(
        given["url"],
        connections=CountingConnections(given["url"]),
        operator_timeout_seconds=given.get("timeout", 10),
        secrets_dir=Path(given["secrets_dir"]),
        source_secrets_dir=Path(given["source_secrets_dir"]),
    )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()  # before the port is told, so that an early request waits, not fails
    print(json.dumps([listener.getsockname()[1], console.token()]), flush=True)
    config = uvicorn.Config(console.app, log_config=None, access_log=False)
    uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
