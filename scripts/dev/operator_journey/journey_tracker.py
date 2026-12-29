"""The synthetic tracker of ``smoke-console-browser.sh`` with what ``smoke-operator-journey.sh``
needs more (``docs/work/M13-24.md`` decisions 4 and 5). It runs in a container beside ``tests/``,
``console_tracker.py`` and the file ``credential``.

``TRACKER_PROJECT`` is the project's name, which the platform shows as the collection's. Once the
container itself asks for ``/gap`` there is one issue more that has a security level which nobody
holds, so a sync says why nobody is given it. (Not from the start: a connection test fails on it.)
The attacker's
address is port 8088: every connection that reaches it is a line of the log, also one that sends
nothing."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from typing import Any

import console_tracker
from tests.connectors.jira.model import Model

ATTACKER_PORT = 8088
GAP = "/gap"
SLOW = 0.4  # seconds, so that a connection test runs long enough to be seen running


def record(**line: Any) -> None:
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


class Handler(console_tracker.Handler):
    def handle_any(self) -> None:
        if self.path == GAP and self.client_address[0] == "127.0.0.1":
            gap(self.model)
            self.path = "/healthz"
        super().handle_any()

    do_GET = handle_any

    def _answer(self, credential: str) -> tuple[int, bytes]:
        status, body = super()._answer(credential)
        if credential == "right":
            time.sleep(SLOW)
            name = json.dumps(os.environ["TRACKER_PROJECT"])[1:-1].encode()
            body = body.replace(b"SMOKE JIRA-CANARY-1 project", name)
        return status, body


def gap(model: Model) -> None:
    """One issue more, changed now, with a security level that nobody holds."""
    model.stamp = lambda: datetime.now(UTC)
    model.add("20002", "10000", "SMOKE-2", (), summary="A synthetic gap", level="100")


class Attacker(ThreadingHTTPServer):
    def verify_request(self, request: Any, address: Any) -> bool:
        record(attacker=address[0])
        return True


def main() -> None:
    model = console_tracker.site()
    Handler.model = model
    attacker = Attacker(("0.0.0.0", ATTACKER_PORT), Handler)
    threading.Thread(target=attacker.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 80), Handler).serve_forever()


if __name__ == "__main__":
    main()
