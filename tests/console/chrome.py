"""Drive the machine's Chrome over ``--remote-debugging-pipe`` with the standard library only.

Chrome speaks the DevTools protocol on two file descriptors: it reads commands on 3 and writes
answers and events on 4, each a JSON text that ends with a NUL. One browser runs for the session,
headless, with a profile directory of its own and with every name but ``127.0.0.1`` resolved to
nothing. ``tests/console/page.py`` opens the pages.

Its stderr goes to a file beside the profile, and every error that says it ended holds the end of
that file. A start that fails is tried once more, with a new process and profile; nothing else is
(``docs/work/M12-119.md``).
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
import warnings
from collections.abc import Callable
from typing import Any

import pytest

from brain.testing import services

PATH_VARIABLE = "BRAIN_TEST_CHROME"
NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
START_LIMIT = 30.0
CALL_LIMIT = 20.0
TAIL_LIMIT = 4096
"""The most bytes of Chrome's stderr that an error holds."""
CANNOT_EXECUTE = 126
# Puts the two pipe ends on descriptors 3 and 4 in the child, then becomes Chrome.
LAUNCHER = """
import fcntl, os, sys
read, write = (fcntl.fcntl(int(fd), fcntl.F_DUPFD, 10) for fd in sys.argv[1:3])
os.dup2(read, 3)
os.dup2(write, 4)
try:
    os.execv(sys.argv[3], sys.argv[3:])
except OSError as error:
    print(f"cannot execute {sys.argv[3]}: {error}", file=sys.stderr)
    sys.exit(126)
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


class ChromeStartWarning(UserWarning):
    """Chrome started only the second time."""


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
        try:
            self._start(path)
            return
        except ChromeError as error:
            if self.process.returncode == CANNOT_EXECUTE:
                raise
            first = str(error)
        try:
            self._start(path)
        except ChromeError as second:
            text = f"Chrome did not start, twice.\nFirst start: {first}\nSecond start: {second}"
            raise ChromeError(text) from second
        with warnings.catch_warnings():  # the run makes errors of warnings; this one is a note
            warnings.simplefilter("default", ChromeStartWarning)
            text = f"Chrome started only the second time. First start: {first}"
            warnings.warn(ChromeStartWarning(text), stacklevel=2)

    def _start(self, path: str) -> None:
        """One process with a new profile; on a failure nothing of it is left."""
        self.directory = tempfile.mkdtemp(prefix="brain-console-chrome-")
        self.profile = os.path.join(self.directory, "profile")
        self._errors = os.path.join(self.directory, "stderr")
        command_read, self._write = os.pipe()
        read, answer_write = os.pipe()
        arguments = [path, *FLAGS, f"--user-data-dir={self.profile}"]
        if os.geteuid() == 0:  # Chrome's sandbox does not start as root
            arguments.append("--no-sandbox")
        with open(self._errors, "wb") as errors:
            self.process = subprocess.Popen(
                [
                    *(sys.executable, "-c", LAUNCHER, str(command_read), str(answer_write)),
                    *arguments,
                    "about:blank",
                ],
                pass_fds=(command_read, answer_write),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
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
        try:
            self.version = str(self.call("Browser.getVersion", limit=START_LIMIT)["product"])
        except BaseException:
            self._end()
            raise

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
        try:
            while data:
                data = data[os.write(self._write, data) :]
        except OSError as error:
            raise ChromeError(f"{method}: Chrome ended; {self._state(ended=True)}") from error
        deadline = time.monotonic() + limit
        with self._changed:
            while number not in self._answers and not self._over:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
            answer = self._answers.pop(number, None)
            over = self._over
        if answer is None:
            what = "Chrome ended" if over else f"no answer in {limit:g} s"
            raise ChromeError(f"{method}: {what}; {self._state(ended=over)}")
        if "error" in answer:
            raise ChromeError(f"{method}: {answer['error'].get('message')}")
        result: dict[str, Any] = answer["result"]
        return result

    def _state(self, ended: bool) -> str:
        """Whether the process has ended, and the end of what it wrote to stderr."""
        if ended:  # the pipe closes a moment before the system has the exit code
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(1)
        code = self.process.poll()
        state = "had not ended" if code is None else f"had ended with code {code}"
        tail = b""
        with contextlib.suppress(OSError), open(self._errors, "rb") as errors:
            errors.seek(max(0, errors.seek(0, os.SEEK_END) - TAIL_LIMIT))
            tail = errors.read(TAIL_LIMIT)
        return f"the process {state}; the end of its stderr:\n{tail.decode(errors='replace')}"

    def close(self) -> None:
        """End the process (its whole group) and remove the profile."""
        with contextlib.suppress(ChromeError, OSError):
            self.call("Browser.close", limit=5)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(10)
        self._end()

    def _end(self) -> None:
        """Kill the process group, wait for the process, and remove what it had on disk."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(10)
        self._reader.join(10)
        os.close(self._write)
        for _ in range(50):  # a helper process may still be writing for a moment
            shutil.rmtree(self.directory, ignore_errors=True)
            if not os.path.exists(self.directory):
                return
            time.sleep(0.05)
        raise ChromeError("the profile directory could not be removed")
