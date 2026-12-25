"""One page of the test browser, in a browser context of its own.

Input is real: mouse and key events go through Chrome's input pipeline. Everything the page reports
as wrong (an uncaught error, a console error, a policy violation) and every request to another host
is collected, and :meth:`Page.finish` fails the test for it.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from tests.console.chrome import Browser

LIMIT = 8.0
# Runs before the page's own scripts: the 30-second timer is called by the test instead of the
# clock, the clock is three hours off, and a policy violation is a console error.
PRELUDE = """
(() => {
  const real = window.setInterval;
  const RealDate = Date;
  window.testTicks = [];
  window.setInterval = (run, ms, ...rest) => {
    if (ms === 30000) { window.testTicks.push(run); return 0; }
    return real(run, ms, ...rest);
  };
  const off = 3 * 3600 * 1000;
  Date.now = (now => () => now.call(RealDate) + off)(Date.now);
  window.Date = new Proxy(RealDate, {
    construct: (target, args) => args.length === 0 ? new target(target.now()) : new target(...args),
  });
  document.addEventListener("securitypolicyviolation", (event) =>
    console.error("policy violation: " + event.violatedDirective));
})();
"""
FIND = """
((selector, text) => [...document.querySelectorAll(selector)].find((element) =>
  element.checkVisibility({ visibilityProperty: true })
  && (text === null || element.textContent.trim() === text)))
"""
KEYS = {
    " ": ("Space", 32, " "),
    "Enter": ("Enter", 13, "\r"),
    "Tab": ("Tab", 9, ""),
    "Escape": ("Escape", 27, ""),
    "ArrowRight": ("ArrowRight", 39, ""),
    "ArrowLeft": ("ArrowLeft", 37, ""),
    "End": ("End", 35, ""),
}
CLICKABLE = "button, a, summary, label, h2"


class Page:
    def __init__(self, browser: Browser, origin: str) -> None:
        self.browser = browser
        self.origin = origin
        self.context = browser.call("Target.createBrowserContext")["browserContextId"]
        self.target = browser.call(
            "Target.createTarget", {"url": "about:blank", "browserContextId": self.context}
        )["targetId"]
        self.session = browser.call(
            "Target.attachToTarget", {"targetId": self.target, "flatten": True}
        )["sessionId"]
        self.errors: list[str] = []
        self.console: list[str] = []
        self.foreign: list[str] = []
        self.expect_errors = False
        self._lock = threading.Lock()
        browser.listen(self.session, self._event)
        for domain in ("Page", "Runtime", "Log", "Network", "DOM", "Accessibility"):
            self.call(f"{domain}.enable")
        self.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        self.call("Page.addScriptToEvaluateOnNewDocument", {"source": PRELUDE})
        self.size(1280, 900)

    # The protocol.

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.browser.call(method, params, self.session)

    def _event(self, method: str, params: dict[str, Any]) -> None:
        with self._lock:
            if method == "Runtime.exceptionThrown":
                details = params["exceptionDetails"]
                text = details.get("exception", {}).get("description", details["text"])
                self.errors.append(f"uncaught: {text}")
            elif method == "Runtime.consoleAPICalled":
                text = " ".join(str(arg.get("value", "")) for arg in params["args"])
                self.console.append(text)
                if params["type"] in ("error", "assert"):
                    self.errors.append(f"console: {text}")
            elif method == "Log.entryAdded":
                entry = params["entry"]
                self.console.append(entry["text"])
                # An HTTP error status that the test scripted is logged by the network layer.
                if entry["level"] == "error" and entry["source"] != "network":
                    self.errors.append(f"log: {entry['text']}")
            elif method == "Network.requestWillBeSent":
                url = params["request"]["url"]
                parts = urlsplit(url)
                if f"{parts.scheme}://{parts.netloc}" != self.origin:
                    self.foreign.append(url)

    def finish(self) -> None:
        """Close the page; fail when it did something wrong."""
        try:
            self.js("0")  # events sent before this answer have arrived
        finally:
            self.browser.forget(self.session)
            self.browser.call("Target.disposeBrowserContext", {"browserContextId": self.context})
        assert self.foreign == []
        assert self.expect_errors or self.errors == []

    # Looking.

    def js(self, expression: str, *values: Any) -> Any:
        """The value of ``expression``; ``values`` are ``$0``, ``$1``, ... in it."""
        names = ", ".join(f"${place}" for place in range(len(values)))
        source = f"(async ({names}) => ({expression}))({', '.join(map(json.dumps, values))})"
        answer = self.call(
            "Runtime.evaluate",
            {"expression": source, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in answer:
            details = answer["exceptionDetails"]
            raise AssertionError(details.get("exception", {}).get("description", details["text"]))
        return answer["result"].get("value")

    def wait(self, expression: str, *values: Any, limit: float = LIMIT) -> Any:
        """Wait until ``expression`` is true and return its value."""
        deadline = time.monotonic() + limit
        while True:
            value = self.js(f"(v => v instanceof Node || v)({expression})", *values)
            if value:
                return value
            if time.monotonic() > deadline:
                shown = str(self.js("document.body.innerText"))[:1500]
                raise AssertionError(f"never true: {expression} {values}\n{shown}")
            time.sleep(0.01)

    def text(self, selector: str) -> str:
        return str(self.js("document.querySelector($0).textContent", selector))

    def texts(self, selector: str) -> list[str]:
        """The texts of the visible elements of ``selector``."""
        return list(
            self.js(
                "[...document.querySelectorAll($0)].filter(e => e.checkVisibility())"
                ".map(e => e.textContent)",
                selector,
            )
        )

    def visible_text(self) -> str:
        return str(self.js("document.body.innerText"))

    def wait_text(self, text: str, limit: float = LIMIT) -> None:
        self.wait("document.body.innerText.includes($0)", text, limit=limit)

    def exists(self, selector: str, text: str | None = None) -> bool:
        return bool(self.js(f"{FIND}($0, $1) !== undefined", selector, text))

    def tree(self) -> list[dict[str, Any]]:
        """The accessibility tree: role, name, description and properties of each node."""
        nodes = []
        for node in self.call("Accessibility.getFullAXTree")["nodes"]:
            if node.get("ignored"):
                continue
            entry = {
                "role": node.get("role", {}).get("value"),
                "name": node.get("name", {}).get("value", ""),
                "description": node.get("description", {}).get("value", ""),
            }
            for each in node.get("properties", []):
                entry[each["name"]] = each["value"].get("value")
            nodes.append(entry)
        return nodes

    def screenshot(self) -> bytes:
        return base64.b64decode(
            self.call("Page.captureScreenshot", {"captureBeyondViewport": True})["data"]
        )

    # Doing.

    def quiet(self) -> None:
        """After this, what the server had already sent has reached the page: a round trip of the
        page's own, then a turn of its loop. For tests that nothing more happens."""
        self.js(
            "(async () => { for (let i = 0; i < 3; i += 1) {"
            " await (await fetch('static/icon.svg', { cache: 'no-store' })).text();"
            " await new Promise((done) => setTimeout(done)); } })()"
        )

    def size(self, width: int, height: int) -> None:
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )

    def media(self, *, dark: bool = False, reduced: bool = False) -> None:
        self.call(
            "Emulation.setEmulatedMedia",
            {
                "features": [
                    {"name": "prefers-color-scheme", "value": "dark" if dark else "light"},
                    {
                        "name": "prefers-reduced-motion",
                        "value": "reduce" if reduced else "no-preference",
                    },
                ]
            },
        )

    def open(self, path: str = "/") -> None:
        self.call("Page.navigate", {"url": self.origin + path})
        self.wait("document.readyState === 'complete' && document.querySelector('#main > *')")

    def point(self, selector: str, text: str | None = None) -> tuple[float, float]:
        """The middle of a visible element, which must be on top there."""
        found = self.wait(
            f"(() => {{ const e = {FIND}($0, $1); if (!e) return null;"
            " e.scrollIntoView({ block: 'center', behavior: 'instant' });"
            " const r = e.getBoundingClientRect();"
            " const x = r.x + Math.min(r.width / 2, 200), y = r.y + r.height / 2;"
            " const top = document.elementFromPoint(x, y);"
            " return top && (e.contains(top) || top.contains(e)) ? [x, y] : null; })()",
            selector,
            text,
        )
        return found[0], found[1]

    def mouse(self, kind: str, x: float, y: float) -> None:
        pressed = kind == "mousePressed"
        params: dict[str, Any] = {"type": kind, "x": x, "y": y}
        if kind != "mouseMoved":
            params |= {"button": "left", "clickCount": 1, "buttons": 1 if pressed else 0}
        self.call("Input.dispatchMouseEvent", params)

    def click(self, text: str | None = None, selector: str = CLICKABLE) -> None:
        x, y = self.point(selector, text)
        self.mouse("mouseMoved", x, y)
        self.mouse("mousePressed", x, y)
        self.mouse("mouseReleased", x, y)

    def key(self, name: str, *, up: bool = True, down: bool = True, repeat: bool = False) -> None:
        code, number, text = KEYS[name]
        params = {"key": name, "code": code, "windowsVirtualKeyCode": number}
        if down:
            kind = "keyDown" if text else "rawKeyDown"
            extra = {"text": text} if text else {}
            self.call(
                "Input.dispatchKeyEvent", {"type": kind, "autoRepeat": repeat, **params, **extra}
            )
        if up:
            self.call("Input.dispatchKeyEvent", {"type": "keyUp", **params})

    def focus(self, selector: str, text: str | None = None) -> None:
        self.js(f"{FIND}($0, $1).focus()", selector, text)

    def fill(self, label: str, value: str) -> None:
        """Replace the text of the field with this label, as typing does."""
        self.wait(
            "[...document.querySelectorAll('label')].some(e => e.textContent === $0 && e.control)",
            label,
        )
        self.js(
            "(() => { const e = [...document.querySelectorAll('label')]"
            ".find(e => e.textContent === $0).control; e.focus(); e.select(); })()",
            label,
        )
        if value:
            self.call("Input.insertText", {"text": value})
        else:
            self.js("document.execCommand('delete')")

    def value(self, label: str) -> str:
        return str(
            self.js(
                "[...document.querySelectorAll('label')]"
                ".find(e => e.textContent === $0).control.value",
                label,
            )
        )

    def tick(self) -> None:
        """Let the page's 30-second timer fire once."""
        self.js("window.testTicks.forEach(run => run())")
