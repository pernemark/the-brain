"""The authenticator of the callers (``docs/work/M10-19.md`` criteria 1, 2, 3 and 8), through the
guard and with real files. Generated tokens only."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from brain.config import Settings
from brain.core import caller_tokens
from brain.core.caller_tokens import CallerTokenAuthenticator
from brain.core.identity import (
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
    authenticate,
)
from brain.core.log import JsonFormatter

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
# Canaries: neither may appear in a log record, an error or a `repr`.
TOKEN = "canarytoken" + secrets.token_hex(32)
NAME = "canary-name"


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def line(token: str, name: str) -> str:
    return f"{sha(token)} {name}\n"


GOOD = line(TOKEN, NAME).encode()
OTHER = sha("x" * 32)


class Files:
    def __init__(self, directory: Path) -> None:
        self.settings = Settings(secrets_dir=directory)
        self.file = directory / "caller_tokens"

    def write(self, content: bytes) -> None:
        self.file.write_bytes(content)

    def authenticator(self) -> CallerTokenAuthenticator:
        return CallerTokenAuthenticator(self.settings, clock=lambda: NOW)


@pytest.fixture
def files(tmp_path: Path) -> Files:
    return Files(tmp_path)


async def ask(authenticator: CallerTokenAuthenticator, token: str = TOKEN) -> Caller:
    return await authenticate(authenticator, token, now=lambda: NOW)


async def refused(
    authenticator: CallerTokenAuthenticator,
    token: str = TOKEN,
    kind: type[AuthenticationFailed] = AuthenticationFailed,
) -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await ask(authenticator, token)
    assert type(info.value) is kind
    assert str(info.value) == "authentication failed"
    assert info.value.__cause__ is None
    assert info.value.__context__ is None
    nothing_told(repr(info.value), repr(authenticator))


def nothing_told(*texts: str) -> None:
    for text in texts:
        for canary in (TOKEN, sha(TOKEN), NAME, "pytest-of-"):  # the last: the path of the file
            assert canary not in text


def reasons(caplog: pytest.LogCaptureFixture) -> list[str]:
    nothing_told(*(JsonFormatter().format(record) for record in caplog.records))
    nothing_told(*(repr(record.__dict__) for record in caplog.records))
    fields = [r.__dict__["fields"] for r in caplog.records if r.name == caller_tokens.__name__]
    assert all(set(each) == {"reason"} for each in fields)
    return [each["reason"] for each in fields]


def padded(size: int) -> bytes:
    return GOOD + b"#" * (size - len(GOOD) - 1) + b"\n"


def entries(count: int) -> bytes:
    more = "".join(line(f"{number:032d}", f"service-{number}") for number in range(count - 1))
    return GOOD + more.encode()


def after(last: str | bytes) -> bytes:
    """A fault as the last line, after a good one."""
    return GOOD + (last.encode() if isinstance(last, str) else last)


FAULTS: dict[str, tuple[bytes, str]] = {
    "empty": (b"", "empty"),
    "only-comments": (b"# a\n\n# b\n", "empty"),
    "one-byte-over": (padded(64 * 1024 + 1), "too_large"),
    "one-entry-over": (entries(257), "too_large"),
    "not-utf-8": (after(b"# \xff\n"), "malformed"),
    "short-digest": (after(f"{OTHER[:-1]} other\n"), "malformed"),
    "long-digest": (after(f"{OTHER}0 other\n"), "malformed"),
    "upper-case": (after(f"{OTHER.upper()} other\n"), "malformed"),
    "no-name": (after(f"{OTHER}\n"), "malformed"),
    "empty-name": (after(f"{OTHER} \n"), "malformed"),
    "no-space": (after(f"{OTHER}other\n"), "malformed"),
    "two-spaces": (after(f"{OTHER}  other\n"), "malformed"),
    "space-after": (after(f"{OTHER} other \n"), "malformed"),
    "space-before": (after(f" {OTHER} other\n"), "malformed"),
    "a-tab": (after(f"{OTHER}\tother\n"), "malformed"),
    "carriage-return": (after(f"{OTHER} other\r\n"), "malformed"),
    "only-a-return": (after("\r\n"), "malformed"),
    "bad-name": (after(f"{OTHER} Other\n"), "malformed"),
    "name-twice": (after(f"{OTHER} {NAME}\n"), "duplicate"),
    "digest-twice": (after(line(TOKEN, "other")), "duplicate"),
    "line-twice": (GOOD + GOOD, "duplicate"),
}


@pytest.mark.parametrize(("content", "reason"), FAULTS.values(), ids=FAULTS.keys())
async def test_a_faulty_file_counts_for_nothing(
    files: Files, caplog: pytest.LogCaptureFixture, content: bytes, reason: str
) -> None:
    caplog.set_level(logging.DEBUG)
    files.write(content)
    authenticator = files.authenticator()
    await refused(authenticator)
    await refused(authenticator)
    assert reasons(caplog) == [reason]


@pytest.mark.parametrize(
    "content",
    [
        GOOD,
        GOOD.rstrip(b"\n"),
        b"# who\n\n" + GOOD + b"\n\n",
        padded(64 * 1024),
        entries(256),
    ],
    ids=["one", "no-newline", "comments", "bytes-at-the-bound", "entries-at-the-bound"],
)
async def test_a_usable_file(files: Files, content: bytes) -> None:
    files.write(content)
    assert await ask(files.authenticator()) == Caller("service", NAME, NOW + timedelta(seconds=60))


@pytest.mark.parametrize("what", ["missing", "directory"])
async def test_no_file(files: Files, caplog: pytest.LogCaptureFixture, what: str) -> None:
    if what == "directory":
        files.file.mkdir()
    authenticator = files.authenticator()
    await refused(authenticator)
    await refused(authenticator)
    assert reasons(caplog) == ["unavailable"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
async def test_no_right_to_read(files: Files, caplog: pytest.LogCaptureFixture) -> None:
    files.write(GOOD)
    files.file.chmod(0o000)
    await refused(files.authenticator())
    assert reasons(caplog) == ["unavailable"]


async def test_one_warning_for_each_change_of_reason(
    files: Files, caplog: pytest.LogCaptureFixture
) -> None:
    authenticator = files.authenticator()
    await refused(authenticator)  # unavailable
    files.write(b"")
    await refused(authenticator)
    await refused(authenticator)
    files.write(GOOD)
    await ask(authenticator)
    await refused(authenticator, "w" * 32)  # a wrong token is no warning
    files.write(b"")
    await refused(authenticator)  # empty again, after a usable one
    assert reasons(caplog) == ["unavailable", "empty", "empty"]


LONG = "a" * 4096
SHORTEST = "b" * 32
LISTED = {"shortest": SHORTEST, "longest": LONG, "short": "c" * 31, "long": "d" * 4097}
LISTED["form"] = "e" * 31 + "!"


@pytest.fixture
def listed(files: Files) -> CallerTokenAuthenticator:
    files.write(GOOD + "".join(line(token, name) for name, token in LISTED.items()).encode())
    return files.authenticator()


async def test_the_right_token_names_its_own_entry(listed: CallerTokenAuthenticator) -> None:
    assert (await ask(listed)).identity == NAME
    assert (await ask(listed, SHORTEST)).identity == "shortest"
    assert (await ask(listed, LONG)).identity == "longest"


@pytest.mark.parametrize(
    "token",
    [
        "w" * 40,
        TOKEN[:-1] + ("0" if TOKEN[-1] != "0" else "1"),
        TOKEN[:-1],
        TOKEN + "0",
        TOKEN.upper(),
        TOKEN + " ",
        " " + TOKEN,
        sha(TOKEN),
        LISTED["short"],
        LISTED["long"],
        LISTED["form"],
        "",
        "\ud800" * 32,
    ],
    ids=[
        "wrong",
        "one-off",
        "one-short",
        "one-long",
        "case",
        "space-after",
        "space-before",
        "the-digest",
        "31-listed",
        "4097-listed",
        "form-listed",
        "empty",
        "surrogates",
    ],
)
async def test_a_refused_token(listed: CallerTokenAuthenticator, token: str) -> None:
    await refused(listed, token)
    with pytest.raises(AuthenticationFailed):
        await listed.authenticate(token)  # without the guard's own bound on the length


@pytest.mark.parametrize("match", ["first", "last", "none"])
async def test_every_entry_is_compared(
    files: Files, monkeypatch: pytest.MonkeyPatch, match: str
) -> None:
    tokens = [character * 32 for character in "fghij"]
    files.write("".join(line(t, f"n{i}") for i, t in enumerate(tokens)).encode())
    compared: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def counting(one: bytes, two: bytes) -> bool:
        compared.append((one, two))
        return real(one, two)

    monkeypatch.setattr(hmac, "compare_digest", counting)
    authenticator = files.authenticator()
    if match == "none":
        await refused(authenticator, "w" * 32)
    else:
        number = 0 if match == "first" else 4
        assert (await ask(authenticator, tokens[number])).identity == f"n{number}"
    assert [two for _, two in compared] == [bytes.fromhex(sha(t)) for t in tokens]


class Held:
    """The path of the file, whose reads can be held in their thread or made to raise."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.opened = 0
        self.free = threading.Event()
        self.entered = threading.Event()
        self.error: Exception | None = None

    def open(self, mode: str) -> BinaryIO:
        self.opened += 1
        found: BinaryIO = self.file.open(mode)  # type: ignore[assignment]  # the content of now
        self.entered.set()
        assert self.free.wait(30)
        if self.error is not None:
            found.close()
            raise self.error
        return found


@contextmanager
def held(authenticator: CallerTokenAuthenticator, file: Path) -> Iterator[Held]:
    path = Held(file)
    real, authenticator._path = authenticator._path, path  # type: ignore[assignment]
    try:
        yield path
    finally:
        path.free.set()
        authenticator._path = real


@pytest.mark.parametrize("token", [TOKEN, "w" * 32], ids=["good", "bad"])
@pytest.mark.parametrize("how", ["slow", "error"])
async def test_nobody_has_judged(
    files: Files,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    how: str,
    token: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(caller_tokens, "read_timeout_seconds", 0.05)
    files.write(GOOD)
    authenticator = files.authenticator()
    with held(authenticator, files.file) as path:
        if how == "error":
            path.error = RuntimeError(f"{NAME} {TOKEN}")
            path.free.set()
            monkeypatch.setattr(caller_tokens, "read_timeout_seconds", 30)
        await refused(authenticator, token, AuthenticationUndecided)
        # A token without the form is refused at once, and nothing is read for it.
        opened = path.opened
        await refused(authenticator, "short")
        assert path.opened == opened
    assert reasons(caplog) == [how]


async def test_what_a_read_gave_tells_nothing() -> None:
    table = caller_tokens.parse(GOOD)
    assert table.entries
    done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    done.set_result((table,))
    nothing_told(repr(table), str(table), repr(done))
    assert repr(table) == "<Table>"
