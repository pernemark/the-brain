"""The second authenticator of ``brain.core.operator_token``, for the operator MCP server
(``docs/work/M13-15.md`` decision 2, criterion 3), through the guard and with real files. What it
has in common with the first is in ``test_operator_token.py``. Generated tokens only."""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from brain.config import Settings
from brain.core import operator_token
from brain.core.identity import AuthenticationFailed, Caller, authenticate
from brain.core.log import JsonFormatter
from brain.core.operator_token import (
    MALFORMED,
    NOT_TOLD,
    OPERATOR_MCP_TOKEN_SECRET,
    OPERATOR_TOKEN_SECRET,
    SAME,
    SECOND_THREAD_NAME,
    SLOW,
    UNAVAILABLE,
    OperatorTokenAuthenticator,
)

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


class Files:
    def __init__(self, directory: Path) -> None:
        self.settings = Settings(secrets_dir=directory)
        self.console = directory / "operator_token"
        self.mcp = directory / "operator_mcp_token"
        self.console_token = secrets.token_hex(32)
        self.mcp_token = secrets.token_hex(32)
        self.console.write_text(self.console_token + "\n")
        self.mcp.write_text(self.mcp_token + "\n")

    def second(self) -> OperatorTokenAuthenticator:
        return OperatorTokenAuthenticator(
            self.settings, clock=lambda: NOW, secret=OPERATOR_MCP_TOKEN_SECRET, name="operator-mcp"
        )

    def first(self) -> OperatorTokenAuthenticator:
        return OperatorTokenAuthenticator(self.settings, clock=lambda: NOW)


@pytest.fixture
def files(tmp_path: Path) -> Files:
    return Files(tmp_path)


async def ask(authenticator: OperatorTokenAuthenticator, token: str) -> Caller:
    return await authenticate(authenticator, token, now=lambda: NOW)


async def refused(authenticator: OperatorTokenAuthenticator, token: str) -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await ask(authenticator, token)
    assert str(info.value) == "authentication failed"
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def reasons(caplog: pytest.LogCaptureFixture) -> list[str]:
    fields = [r.__dict__["fields"] for r in caplog.records if r.name == operator_token.__name__]
    assert all(set(each) == {"reason", "file"} for each in fields)
    assert all(each["file"] == OPERATOR_MCP_TOKEN_SECRET for each in fields)
    return [each["reason"] for each in fields]


async def test_each_file_has_its_own_token_and_its_own_caller(files: Files) -> None:
    first, second = files.first(), files.second()
    assert await ask(second, files.mcp_token) == Caller(
        "service", "operator-mcp", NOW + timedelta(seconds=60)
    )
    assert (await ask(first, files.console_token)).identity == "operator"
    await refused(second, files.console_token)
    await refused(first, files.mcp_token)


def test_another_file_has_no_authenticator(files: Files) -> None:
    with pytest.raises(KeyError):
        OperatorTokenAuthenticator(files.settings, secret="database_password")


async def test_rotated_deleted_and_malformed(
    files: Files, caplog: pytest.LogCaptureFixture
) -> None:
    second, old = files.second(), files.mcp_token
    new = secrets.token_hex(32)
    files.mcp.write_text(new)
    await refused(second, old)
    assert await ask(second, new)
    assert reasons(caplog) == []
    files.mcp.write_text("short")
    await refused(second, "short")
    files.mcp.unlink()
    await refused(second, new)
    assert reasons(caplog) == [MALFORMED, UNAVAILABLE]


@pytest.mark.parametrize("ends", [("", ""), ("\n", ""), ("", "\n"), ("\n", "\n")])
async def test_two_files_with_one_token_refuse_here_and_not_at_the_console(
    files: Files, caplog: pytest.LogCaptureFixture, ends: tuple[str, str]
) -> None:
    one = files.console_token
    files.console.write_text(one + ends[0])
    files.mcp.write_text(one + ends[1])
    first, second = files.first(), files.second()
    for _ in range(3):
        await refused(second, one)
        await refused(second, "wrong")
        assert (await ask(first, one)).identity == "operator"
    assert reasons(caplog) == [SAME]
    files.mcp.write_text(files.mcp_token)
    assert (await ask(second, files.mcp_token)).identity == "operator-mcp"
    files.mcp.write_text(one)
    await refused(second, one)
    assert reasons(caplog) == [SAME, SAME]


@pytest.mark.parametrize("content", [None, b"", b"short", b"\xff\xfe", b"a b " * 20], ids=repr)
async def test_nothing_to_be_equal_to(
    files: Files, caplog: pytest.LogCaptureFixture, content: bytes | None
) -> None:
    files.console.unlink()
    if content is not None:
        files.console.write_bytes(content)
    assert await ask(files.second(), files.mcp_token)
    assert reasons(caplog) == []


async def test_a_console_file_that_cannot_be_read_refuses(
    files: Files, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory for real; the right to read by a stand-in, since root reads every file."""
    second = files.second()
    files.console.unlink()
    files.console.mkdir()
    await refused(second, files.mcp_token)
    files.console.rmdir()
    assert await ask(second, files.mcp_token)
    real = Path.read_bytes

    def denied(path: Path) -> bytes:
        if path == files.console:
            raise PermissionError(13, "canary", str(path))
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", denied)
    await refused(second, files.mcp_token)
    assert reasons(caplog) == [NOT_TOLD, NOT_TOLD]


@pytest.mark.parametrize("slow", ["console", "mcp"])
async def test_either_file_that_hangs_refuses_and_leaves_the_console_s_thread_alone(
    files: Files, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    release, real = threading.Event(), Path.read_bytes
    hung: Path = getattr(files, slow)

    def read(path: Path) -> bytes:
        if path == hung and threading.current_thread().name == SECOND_THREAD_NAME:
            assert release.wait(30)
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(operator_token, "read_timeout_seconds", 0.2)
    try:
        await refused(files.second(), files.mcp_token)
        assert (await ask(files.first(), files.console_token)).identity == "operator"
    finally:
        release.set()
    assert reasons(caplog) == [SLOW]


async def test_nothing_of_either_file_is_told(
    files: Files, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    second = files.second()
    canaries = [files.console_token, files.mcp_token, str(files.mcp.parent)]
    said = repr(second) + repr(await ask(second, files.mcp_token))

    def unreadable() -> None:
        files.console.unlink()
        files.console.mkdir()

    states: list[Callable[[], object]] = [
        lambda: files.mcp.write_text(files.console_token),
        unreadable,
        files.mcp.unlink,
    ]
    for change in states:
        change()
        with pytest.raises(AuthenticationFailed) as info:
            await second.authenticate(files.console_token)
        said += repr(info.value) + repr(info.value.__context__)
    assert reasons(caplog) == [SAME, NOT_TOLD, UNAVAILABLE]
    for record in caplog.records:
        said += JsonFormatter().format(record) + repr(record.args)
    assert not [canary for canary in canaries if canary in said]


def test_the_names_are_the_ones_of_the_work_file() -> None:
    assert (OPERATOR_TOKEN_SECRET, OPERATOR_MCP_TOKEN_SECRET) == (
        "operator_token",
        "operator_mcp_token",
    )
