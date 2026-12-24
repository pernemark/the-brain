"""A page that also keeps what the browser asked and got (``docs/work/M13-13.md`` decision 7)."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

from console_stack import need
from tests.console.chrome import Browser, ChromeError
from tests.console.page import Page

BUFFER = 64 * 1024 * 1024


class RecordingPage(Page):
    """``asked``: every address by request id. ``answers``: status, headers and body of each."""

    def __init__(self, browser: Browser, origin: str) -> None:
        self.asked: dict[str, str] = {}
        self.documents = 0
        self.statuses: dict[str, int] = {}
        self.headers: dict[str, list[str]] = {}
        self.finished: list[str] = []
        self.dropped: dict[str, bool] = {}
        self.bodies: dict[str, bytes] = {}
        super().__init__(browser, origin)
        sizes = {"maxTotalBufferSize": BUFFER, "maxResourceBufferSize": BUFFER}
        self.call("Network.enable", sizes)

    def _event(self, method: str, params: dict[str, Any]) -> None:
        super()._event(method, params)
        request = str(params.get("requestId", ""))
        with self._lock:
            if method == "Network.requestWillBeSent":
                self.asked[request] = f"{self.asked.get(request, '')} {params['request']['url']}"
                self.documents += params.get("type") == "Document"
            elif method == "Network.responseReceived":
                self.statuses[request] = int(params["response"]["status"])
                # Not the whole record: it can hold the request's headers, so the token too.
                got = {key: params["response"].get(key) for key in ("statusText", "headers")}
                self.headers.setdefault(request, []).append(json.dumps(got))
            elif method == "Network.responseReceivedExtraInfo":
                found = json.dumps(params["headers"]) + str(params.get("headersText", ""))
                self.headers.setdefault(request, []).append(found)
            elif method == "Network.loadingFinished":
                self.finished.append(request)
            elif method == "Network.loadingFailed":
                self.dropped[request] = bool(params.get("canceled"))

    def harvest(self) -> None:
        """Fetch the bodies that have come. An answer without one kept is a failure."""
        deadline = time.monotonic() + 20
        while True:
            self.js("0")  # events sent before this answer have arrived
            with self._lock:
                waiting = set(self.asked) - set(self.finished) - set(self.dropped)
                ready = [each for each in self.finished if each not in self.bodies]
            for request in ready:
                try:
                    body = self.call("Network.getResponseBody", {"requestId": request})
                except ChromeError as error:
                    raise AssertionError(f"an answer's body is not kept: {error}") from None
                text = str(body["body"])
                raw = base64.b64decode(text) if body["base64Encoded"] else text.encode()
                self.bodies[request] = raw
            if not waiting:
                break
            need(time.monotonic() < deadline, "a request of the page has no answer")
            time.sleep(0.1)
        need(all(self.dropped.values()), "a request of the page failed")
        need(set(self.finished) <= set(self.headers), "an answer has no headers")

    def answers(self) -> bytes:
        self.harvest()
        parts = [*self.bodies.values(), *("\n".join(h).encode() for h in self.headers.values())]
        return b"\n".join(parts)

    def addresses(self) -> bytes:
        self.harvest()
        return "\n".join(self.asked.values()).encode()

    def refusals(self) -> list[str]:
        """The answers that are no success, as "status address"."""
        return [
            f"{status}{self.asked[each]}" for each, status in self.statuses.items() if status > 299
        ]
