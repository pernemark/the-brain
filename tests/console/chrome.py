"""Drive the machine's Chrome over ``--remote-debugging-pipe`` with the standard library only.

Chrome speaks the DevTools protocol on two file descriptors: it reads commands on 3 and writes
answers and events on 4, each a JSON text that ends with a NUL. One browser runs for the session,
headless, with a profile directory of its own and with every name but ``127.0.0.1`` resolved to
nothing. ``tests/console/page.py`` opens the pages.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from brain.testing import services

PATH_VARIABLE = "BRAIN_TEST_CHROME"
NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
START_LIMIT = 30.0
CALL_LIMIT = 20.0
# Puts the two pipe ends on descriptors 3 and 4 in the child, then becomes Chrome.
LAUNCHER = """
import fcntl, os, sys
read, write = (fcntl.fcntl(int(fd), fcntl.F_DUPFD, 10) for fd in sys.argv[1:3])
os.dup2(read, 3)
os.dup2(write, 4)
os.execv(sys.argv[3], sys.argv[3:])
"""
FLAGS = (
    "--headless=new",
    "--remote-debugging-pipe",
    "--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-gpu",
    "--disable-sync",
    "--password-store=basic",
    "--use-mock-keychain",
)


class ChromeError(AssertionError):
    """Chrome refused a command or did not answer in time."""


def chrome_path() -> str:
    """Chrome's path; without one the test skips locally and fails in CI."""
    given = services.get(PATH_VARIABLE)
    found = given or next((path for path in map(shutil.which, NAMES) if path), None)
    if found is None or not os.access(found, os.X_OK):
        text = f"no Chrome: install it or set {PATH_VARIABLE}"
        if services.in_ci():
            pytest.fail(text)
        pytest.skip(text)
    return found


class Browser:
    """One Chrome process and its DevTools connection."""

    def __init__(self, path: str) -> None:
        self.profile = tempfile.mkdtemp(prefix="brain-console-chrome-")
        command_read, self._write = os.pipe()
        read, answer_write = os.pipe()
        arguments = [path, *FLAGS, f"--user-data-dir={self.profile}"]
        if os.geteuid() == 0:  # Chrome's sandbox does not start as root
            arguments.append("--no-sandbox")
        self.process = subprocess.Popen(
            [
                *(sys.executable, "-c", LAUNCHER, str(command_read), str(answer_write)),
                *arguments,
                "about:blank",
            ],
            pass_fds=(command_read, answer_write),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        os.close(command_read)
        os.close(answer_write)
        self._changed = threading.Condition()
        self._answers: dict[int, dict[str, Any]] = {}
        self._listeners: dict[str, Callable[[str, dict[str, Any]], None]] = {}
        self._last = 0
        self._over = False
        self._reader = threading.Thread(target=self._read, args=(read,), daemon=True)
        self._reader.start()
        self.version = str(self.call("Browser.getVersion", limit=START_LIMIT)["product"])

    def _read(self, descriptor: int) -> None:
        rest = b""
        with contextlib.suppress(OSError):
            while chunk := os.read(descriptor, 1 << 16):
                *messages, rest = (rest + chunk).split(b"\0")
                for message in messages:
                    self._take(json.loads(message))
        os.close(descriptor)
        with self._changed:
            self._over = True
            self._changed.notify_all()

    def _take(self, message: dict[str, Any]) -> None:
        with self._changed:
            if "id" in message:
                self._answers[message["id"]] = message
                self._changed.notify_all()
                return
            listener = self._listeners.get(message.get("sessionId", ""))
        if listener is not None:
            listener(message["method"], message["params"])

    def listen(self, session: str, listener: Callable[[str, dict[str, Any]], None]) -> None:
        with self._changed:
            self._listeners[session] = listener

    def forget(self, session: str) -> None:
        with self._changed:
            self._listeners.pop(session, None)

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        limit: float = CALL_LIMIT,
    ) -> dict[str, Any]:
        """Send one command and return its result."""
        with self._changed:
            self._last += 1
            number = self._last
        message: dict[str, Any] = {"id": number, "method": method, "params": params or {}}
        if session is not None:
            message["sessionId"] = session
        data = json.dumps(message).encode() + b"\0"
        while data:
            data = data[os.write(self._write, data) :]
        deadline = time.monotonic() + limit
        with self._changed:
            while number not in self._answers:
                left = deadline - time.monotonic()
                if self._over or left <= 0:
                    raise ChromeError(f"{method}: {'Chrome ended' if self._over else 'no answer'}")
                self._changed.wait(left)
            answer = self._answers.pop(number)
        if "error" in answer:
            raise ChromeError(f"{method}: {answer['error'].get('message')}")
        result: dict[str, Any] = answer["result"]
        return result

    def close(self) -> None:
        """End the process (its whole group) and remove the profile."""
        with contextlib.suppress(ChromeError, OSError):
            self.call("Browser.close", limit=5)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(10)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(10)
        self._reader.join(10)
        os.close(self._write)
        for _ in range(50):  # a helper process may still be writing for a moment
            shutil.rmtree(self.profile, ignore_errors=True)
            if not os.path.exists(self.profile):
                return
            time.sleep(0.05)
        raise ChromeError("the profile directory could not be removed")
