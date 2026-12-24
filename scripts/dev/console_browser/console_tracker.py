"""The synthetic issue tracker of ``smoke-console-browser.sh``: the model of
``tests/connectors/jira/`` over plain HTTP on port 80 (``docs/work/M13-13.md`` decision 2).

It runs in a container of the image ``brain:dev``, beside ``tests/`` and the file ``credential``.
Settings: ``TRACKER_WORD`` (in the one issue) and ``TRACKER_GROUP`` (may browse the one project).

Every request without exactly ``Authorization: Bearer <the entered credential>`` is answered 401,
but for two paths. ``/ready`` answers 200 to anybody: whoever gets it has reached the server.
``/healthz`` answers 200 to the container itself only, so that the healthcheck is never taken for a
request that arrived. One JSON line per request: the client, the method, the path without its query,
the status and whether the credential was right, wrong or missing. Never a header.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.connectors.jira.model import Model, Space
from tests.connectors.jira.server import BASE

ORIGIN = BASE.removesuffix("/jira")
CREDENTIAL = Path(__file__).with_name("credential").read_text().strip()
ISSUE = "20001"


def site() -> Model:
    """One project whose only grant is the group's, one issue and one comment."""
    word, group = os.environ["TRACKER_WORD"], os.environ["TRACKER_GROUP"]
    model = Model(configured=("SMOKE",), members={group: ["u-ann"]}, active={"u-ann": True})
    model.projects = {"10000": Space("SMOKE", groups=[group], by_role=False)}
    model.add(ISSUE, "10000", "SMOKE-1", ("30001",), summary=f"A synthetic issue about {word}")
    return model


class Handler(BaseHTTPRequestHandler):
    model: Model

    def _credential(self) -> str:
        given = self.headers.get("Authorization")
        if given is None:
            return "missing"
        right = hmac.compare_digest(given.encode(), f"Bearer {CREDENTIAL}".encode())
        return "right" if right else "wrong"

    def _answer(self, credential: str) -> tuple[int, bytes]:
        path = self.path.partition("?")[0]
        if path == "/ready":
            return 200, b'{"ready": true}'
        if path == "/healthz" and self.client_address[0] == "127.0.0.1":
            return 200, b"{}"
        if credential != "right":
            return 401, b"{}"
        url = ORIGIN + self.path
        for exchange in self.model.exchanges(url):
            if exchange.matches(self.command, url, tuple(self.headers.items())):
                assert isinstance(exchange.body, bytes)
                return exchange.status, exchange.body
        return 404, b"{}"

    def handle_any(self) -> None:
        credential = self._credential()
        status, body = self._answer(credential)
        self._record(self.command, self.path.partition("?")[0], status, credential)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = handle_any

    def _record(self, method: str, path: str, status: int, credential: str) -> None:
        client = self.client_address[0]
        record = {"client": client, "method": method, "path": path, "status": status}
        # One write for the whole line: every request has a thread of its own, and `print` writes
        # the line break by itself, so another thread's record can get in between (M12-80).
        sys.stdout.write(json.dumps(record | {"credential": credential}) + "\n")
        sys.stdout.flush()

    def log_message(self, format: str, *args: object) -> None:
        """Nothing: the base class would log the request line with its query."""

    def log_error(self, format: str, *args: object) -> None:
        """A request that is no HTTP has arrived too."""
        self._record("?", "?", 400, "missing")


def main() -> None:
    Handler.model = site()
    ThreadingHTTPServer(("0.0.0.0", 80), Handler).serve_forever()


if __name__ == "__main__":
    main()
