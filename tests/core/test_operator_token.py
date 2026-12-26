"""The operator token authenticator (``docs/work/M13-3.md``), through the guard
``brain.core.identity.authenticate`` and with real files. Generated tokens only."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import hmac
import inspect
import logging
import os
import random
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from brain.config import Settings, read_secret
from brain.core import operator_token
from brain.core.identity import (
    AUTHENTICATION_TIMEOUT_SECONDS,
    MAX_CREDENTIAL_LENGTH,
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
    authenticate,
)
from brain.core.log import JsonFormatter
from brain.core.operator_token import (
    CALLER_LIFETIME,
    ERROR,
    MALFORMED,
    OPERATOR_NAME,
    OPERATOR_TOKEN_SECRET,
    SLOW,
    THREAD_NAME,
    UNAVAILABLE,
    OperatorTokenAuthenticator,
)

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
DIRECTORY = "canary-directory-5b1e"


@pytest.fixture
def token() -> str:
    """Random, with a letter at every place the tests change and in both cases."""
    return f"aB{secrets.token_hex(16)}Mm{secrets.token_hex(16)}yZ"


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    path = tmp_path / DIRECTORY
    path.mkdir(mode=0o700)
    return path


@pytest.fixture
def file(directory: Path) -> Path:
    return directory / "operator_token"


@pytest.fixture
def operator(directory: Path) -> OperatorTokenAuthenticator:
    """Built before any test writes the file: building it reads nothing."""
    return OperatorTokenAuthenticator(Settings(secrets_dir=directory), clock=lambda: NOW)


async def ask(
    operator: OperatorTokenAuthenticator, presented: str, *, now: datetime = NOW, wait: float = 5.0
) -> Caller:
    return await authenticate(operator, presented, now=lambda: now, timeout_seconds=wait)


async def refused(operator: OperatorTokenAuthenticator, presented: str) -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await ask(operator, presented)
    assert str(info.value) == "authentication failed"
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


# --- criterion 1: the exact token ----------------------------------------------------------------


@pytest.mark.parametrize("end", ["", "\n"], ids=["bare", "one-newline"])
async def test_the_exact_token_gives_the_operator_for_sixty_seconds(
    operator: OperatorTokenAuthenticator, file: Path, token: str, end: str
) -> None:
    file.write_bytes((token + end).encode())
    caller = await ask(operator, token)
    assert (caller.kind, caller.identity) == ("service", "operator")
    assert caller.expires_at == NOW + timedelta(seconds=60)
    assert await ask(operator, token, now=NOW + timedelta(seconds=59, microseconds=999_999))
    with pytest.raises(AuthenticationFailed):
        await ask(operator, token, now=NOW + timedelta(seconds=60))


async def test_the_default_clock_is_the_real_time(directory: Path, file: Path, token: str) -> None:
    file.write_text(token)
    before = datetime.now(UTC)
    caller = await authenticate(OperatorTokenAuthenticator(Settings(secrets_dir=directory)), token)
    assert before + CALLER_LIFETIME <= caller.expires_at <= datetime.now(UTC) + CALLER_LIFETIME


# --- criterion 2: anything else ------------------------------------------------------------------

WRONG: dict[str, Callable[[str], str]] = {
    "empty": lambda t: "",
    "changed-first": lambda t: "x" + t[1:],
    "changed-middle": lambda t: t.replace("Mm", "Mx"),
    "changed-last": lambda t: t[:-1] + "x",
    "prefix": lambda t: t[:-1],
    "short-prefix": lambda t: t[:4],
    "added": lambda t: t + "x",
    "added-first": lambda t: "x" + t,
    "upper-case": str.upper,
    "lower-case": str.lower,
    "swapped-case": str.swapcase,
    "leading-space": lambda t: " " + t,
    "trailing-space": lambda t: t + " ",
    "trailing-newline": lambda t: t + "\n",
    "fullwidth": lambda t: chr(ord(t[0]) + 0xFEE0) + t[1:],
    "lone-surrogate": lambda t: t + "\ud800",
    "only-a-surrogate": lambda t: "\udfff",
    "digest-hex": lambda t: hashlib.sha256(t.encode()).hexdigest(),
    "digest-latin1": lambda t: hashlib.sha256(t.encode()).digest().decode("latin-1"),
}


@pytest.mark.parametrize("wrong", WRONG.values(), ids=WRONG.keys())
async def test_every_other_credential_is_refused_with_one_text(
    operator: OperatorTokenAuthenticator, file: Path, token: str, wrong: Callable[[str], str]
) -> None:
    file.write_text(token + "\n")
    presented = wrong(token)
    assert presented != token
    await refused(operator, presented)
    assert await ask(operator, token)  # and the token itself still works


# --- criterion 3: a file that is not usable ------------------------------------------------------

UNUSABLE: dict[str, tuple[bytes | None, str]] = {
    "missing": (None, UNAVAILABLE),
    "empty": (b"", UNAVAILABLE),
    "only-a-newline": (b"\n", UNAVAILABLE),
    "not-utf-8": (b"a" * 40 + b"\xff", UNAVAILABLE),
    "31-characters": (b"a" * 31, MALFORMED),
    "31-and-a-newline": (b"a" * 31 + b"\n", MALFORMED),
    "4097-characters": (b"a" * 4097, MALFORMED),
    "a-space-inside": (b"a" * 20 + b" " + b"a" * 20, MALFORMED),
    "a-newline-inside": (b"a" * 20 + b"\n" + b"a" * 20, MALFORMED),
    "two-trailing-newlines": (b"a" * 40 + b"\n\n", MALFORMED),
    "a-carriage-return": (b"a" * 40 + b"\r\n", MALFORMED),
    "not-ascii": (b"a" * 40 + "\u00e9".encode(), MALFORMED),
    "padding-inside": (b"a" * 20 + b"=" + b"a" * 20, MALFORMED),
    "only-padding": (b"=" * 40, MALFORMED),
}


@pytest.mark.parametrize(("content", "reason"), UNUSABLE.values(), ids=UNUSABLE.keys())
async def test_an_unusable_file_refuses_everything(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    content: bytes | None,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    if content is not None:
        file.write_bytes(content)
    own = (content or b"").decode("utf-8", "replace")
    for presented in (own, own.removesuffix("\n"), own.strip(), "", token):
        await refused(operator, presented)
    assert reasons(caplog) == [reason]


async def test_a_directory_in_the_file_s_place_refuses(
    operator: OperatorTokenAuthenticator, file: Path, token: str
) -> None:
    file.mkdir()
    await refused(operator, token)
    await refused(operator, "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
async def test_a_file_without_read_permission_refuses(
    operator: OperatorTokenAuthenticator, file: Path, token: str
) -> None:
    file.write_text(token)
    file.chmod(0o000)
    await refused(operator, token)


@pytest.mark.parametrize("size", [32, MAX_CREDENTIAL_LENGTH])
async def test_the_shortest_and_the_longest_token_are_accepted(
    operator: OperatorTokenAuthenticator, file: Path, size: int
) -> None:
    token = ("aZ09._~+/-" * 500)[: size - 2] + "=="
    file.write_text(token + "\n")
    assert (await ask(operator, token)).identity == OPERATOR_NAME


# --- criterion 4: rotation -----------------------------------------------------------------------


async def test_a_replaced_file_rotates_and_a_deleted_file_locks_out(
    operator: OperatorTokenAuthenticator, file: Path, token: str
) -> None:
    file.write_text(token)
    assert await ask(operator, token)
    new = secrets.token_hex(32)
    staged = file.with_name("staged")
    staged.write_text(new + "\n")
    staged.replace(file)
    await refused(operator, token)
    assert await ask(operator, new)
    file.unlink()
    await refused(operator, new)
    await refused(operator, token)


async def test_each_call_reads_the_file_once(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[Path] = []
    real = Path.read_bytes

    def spy(path: Path) -> bytes:
        reads.append(path)
        return real(path)

    file.write_text(token)
    monkeypatch.setattr(Path, "read_bytes", spy)
    await ask(operator, token)
    assert reads == [file]
    await refused(operator, "wrong")
    assert reads == [file] * 2
    await ask(operator, token)
    assert reads == [file] * 3


# --- criterion 5: a slow file --------------------------------------------------------------------


async def test_a_slow_read_never_blocks_the_loop_and_times_out(
    operator: OperatorTokenAuthenticator, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(name: str, settings: Settings | None = None) -> SecretStr:
        release.wait(30)
        return SecretStr(token)

    monkeypatch.setattr(operator_token, "read_secret", slow)
    turns = 0

    async def other() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0.005)

    task = asyncio.create_task(other())
    try:
        with pytest.raises(AuthenticationFailed) as info:
            await ask(operator, token, wait=0.2)
        assert str(info.value) == "authentication failed"
        assert not release.is_set()
        assert turns > 3
    finally:
        release.set()
        task.cancel()


# --- M13-7 criterion 5: a read that hangs -------------------------------------------------------


class HeldReads:
    """``read_secret`` that reads the file and then waits for its own release."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entered: list[threading.Event] = []
        self.threads: list[threading.Thread] = []
        self._real = read_secret
        monkeypatch.setattr(operator_token, "read_secret", self._read)

    def _read(self, name: str, settings: Settings | None = None) -> SecretStr:
        found = self._real(name, settings)
        gate = threading.Event()
        self.threads.append(threading.current_thread())
        self.entered.append(gate)
        assert gate.wait(30)
        return found

    async def reached(self, count: int) -> None:
        async with asyncio.timeout(10):
            while len(self.entered) < count:
                await asyncio.sleep(0.005)

    def release(self) -> None:
        for gate in self.entered:
            gate.set()


async def test_a_hung_read_refuses_all_with_one_thread_and_one_warning(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    file.write_text(token)
    monkeypatch.setattr(operator_token, "read_timeout_seconds", 0.3)
    held = HeldReads(monkeypatch)
    try:
        asked = [ask(operator, token if n % 2 else "wrong") for n in range(20)]
        found = await asyncio.gather(*asked, return_exceptions=True)
        assert {(type(each), str(each)) for each in found} == {
            (AuthenticationUndecided, "authentication failed")
        }
        assert reasons(caplog) == [SLOW]
        names = [each.name for each in threading.enumerate()]
        assert names.count(THREAD_NAME) == len(held.threads) == 1
        assert held.threads[0].daemon
        assert not [name for name in names if name.startswith("asyncio_")]
    finally:
        held.release()
    monkeypatch.undo()
    assert await ask(operator, token)  # the volume answers again
    file.unlink()
    await refused(operator, token)
    assert reasons(caplog) == [SLOW, UNAVAILABLE]


async def test_a_full_default_pool_does_not_stop_the_read(
    operator: OperatorTokenAuthenticator, file: Path, token: str
) -> None:
    file.write_text(token)
    full = ThreadPoolExecutor(1)
    gate = threading.Event()
    asyncio.get_running_loop().set_default_executor(full)
    full.submit(gate.wait, 30)
    try:
        assert await ask(operator, token)
    finally:
        gate.set()


async def test_one_read_for_all_who_waited_and_none_sees_an_old_token(
    operator: OperatorTokenAuthenticator, file: Path, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    file.write_text(token)
    held = HeldReads(monkeypatch)
    before = asyncio.create_task(ask(operator, token))
    try:
        await held.reached(1)  # it has read the old file
        new = secrets.token_hex(32)
        file.write_text(new)
        old, fresh = (asyncio.create_task(ask(operator, value)) for value in (token, new))
        await asyncio.sleep(0)
        for count in (1, 2):
            await held.reached(count)
            held.release()
        assert (await before).identity == OPERATOR_NAME
        assert (await fresh).identity == OPERATOR_NAME
        with pytest.raises(AuthenticationFailed):
            await old
        assert len(held.threads) == 2
    finally:
        held.release()


def test_the_wait_ends_before_the_guard_s() -> None:
    assert operator_token.read_timeout_seconds == 4.0 < AUTHENTICATION_TIMEOUT_SECONDS


# --- M12-103: one read for all who waited before it began ----------------------------------------


@pytest.fixture
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """No limit of time ends a wait before the test does what it waits for."""
    monkeypatch.setattr(operator_token, "read_timeout_seconds", 60.0)


async def outcomes(asked: Iterable[Awaitable[Caller]]) -> list[object]:
    """For each the operator's name, or the class of its refusal, whose text is always the same."""
    found = await asyncio.gather(*asked, return_exceptions=True)
    texts = {str(each) for each in found if isinstance(each, BaseException)}
    assert texts <= {"authentication failed"}
    return [each.identity if isinstance(each, Caller) else type(each) for each in found]


async def waiting(
    operator: OperatorTokenAuthenticator, presented: Iterable[str]
) -> list[asyncio.Task[Caller]]:
    """All have asked when this returns."""
    asked = [asyncio.create_task(ask(operator, each, wait=60)) for each in presented]
    await asyncio.sleep(0)
    return asked


async def test_each_of_the_group_is_judged_by_its_own_token_and_the_new_file(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    patient: None,
) -> None:
    """Criterion 1, and 2 for the group: the file is replaced while 200 wait."""
    file.write_text(token)
    held = HeldReads(monkeypatch)
    (before,) = await waiting(operator, [token])
    try:
        await held.reached(1)
        new = secrets.token_hex(32)
        presented = [new, token, "wrong", secrets.token_hex(32)] * 50
        group = await waiting(operator, presented)
        file.write_text(new)
        held.release()
        await held.reached(2)
        file.write_text(token)  # after the second read, and before the third
        (late,) = await waiting(operator, [new])
        held.release()
        await held.reached(3)
        held.release()
        assert await outcomes([before]) == [OPERATOR_NAME]
        assert await outcomes(group) == [OPERATOR_NAME, *[AuthenticationFailed] * 3] * 50
        assert await outcomes([late]) == [AuthenticationFailed]
        assert len(held.threads) == 3
    finally:
        held.release()


async def test_after_a_deletion_nobody_comes_in(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    patient: None,
) -> None:
    file.write_text(token)
    held = HeldReads(monkeypatch)
    (before,) = await waiting(operator, [token])
    try:
        await held.reached(1)
        file.unlink()
        after = await waiting(operator, [token] * 20)
        held.release()  # the next read finds no file and so does not wait
        assert await outcomes([before]) == [OPERATOR_NAME]
        assert await outcomes(after) == [AuthenticationFailed] * 20
    finally:
        held.release()


async def test_no_request_is_judged_by_a_file_that_was_replaced_before_it_asked(
    operator: OperatorTokenAuthenticator, file: Path, monkeypatch: pytest.MonkeyPatch, patient: None
) -> None:
    """300 rotations at random moments among 20 askers. What is asserted holds in every order: the
    token before the one that is there when somebody asks is refused, and the one that is there may
    be refused only when it was replaced before the answer."""
    real, chance = read_secret, random.Random(103)
    tokens = [secrets.token_hex(32) for _ in range(301)]
    staged = file.with_name("staged")
    current = 0
    asked = 0

    def late(name: str, settings: Settings | None = None) -> SecretStr:
        found = real(name, settings)
        time.sleep(0.001)  # an old content comes back after the file was replaced
        return found

    def place(number: int) -> None:
        nonlocal current
        staged.write_text(tokens[number])
        staged.replace(file)
        current = number

    async def asker(chance: random.Random) -> None:
        nonlocal asked
        while current < 300:
            there = current
            older = there > 0 and chance.random() < 0.5
            presented = tokens[there - 1] if older else tokens[there]
            (found,) = await outcomes([ask(operator, presented, wait=60)])
            asked += 1
            if older:
                assert found is AuthenticationFailed
            else:
                assert found == OPERATOR_NAME or current > there
            await asyncio.sleep(chance.random() * 0.002)

    monkeypatch.setattr(operator_token, "read_secret", late)
    place(0)
    askers = [asyncio.create_task(asker(random.Random(each))) for each in range(20)]
    for number in range(1, 301):
        await asyncio.sleep(chance.random() * 0.004)
        place(number)
    await asyncio.gather(*askers)
    assert asked >= 20


async def test_a_hanging_volume_takes_nothing_from_who_stays(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    patient: None,
) -> None:
    """Criterion 3: twenty give up at once, the first of the group among them."""
    file.write_text(token)
    held = HeldReads(monkeypatch)
    (before,) = await waiting(operator, [token])
    try:
        await held.reached(1)
        group = await waiting(operator, [token] * 40)
        for each in group[:20]:
            each.cancel()
        await asyncio.wait(group[:20])
        assert len(held.threads) == 1
        for count in (1, 2):
            await held.reached(count)
            held.release()
        assert await outcomes([before, *group[20:]]) == [OPERATOR_NAME] * 21
        assert len(held.threads) == 2
    finally:
        held.release()


async def test_who_waits_for_a_turn_that_never_comes_has_the_same_limit(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Criterion 3: behind a read that hangs, each waits its own time, the turn included, and no
    second thread starts. The guard would let them wait for a minute here."""
    file.write_text(token)
    held = HeldReads(monkeypatch)
    monkeypatch.setattr(operator_token, "read_timeout_seconds", 60.0)
    (first,) = await waiting(operator, [token])
    try:
        await held.reached(1)
        monkeypatch.setattr(operator_token, "read_timeout_seconds", 0.3)
        async with asyncio.timeout(20):
            found = await outcomes(await waiting(operator, [token, "wrong"] * 10))
        assert found == [AuthenticationUndecided] * 20
        assert len(held.threads) == 1
        assert reasons(caplog) == [SLOW]
        held.release()
        await held.reached(2)  # the read that they left is still done
        assert await outcomes([first]) == [OPERATOR_NAME]
    finally:
        held.release()
    monkeypatch.undo()
    assert (await ask(operator, token)).identity == OPERATOR_NAME  # the volume answers again


async def test_a_loop_that_stands_still_over_both_limits_decides_nothing(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Criterion 3: the guard's own limit ends the wait, for every token alike. The log has no
    ``slow`` then: it was not the volume."""
    file.write_text(token)
    monkeypatch.setattr(operator_token, "read_timeout_seconds", 0.2)
    held = HeldReads(monkeypatch)
    try:
        presented = [token, "wrong"] * 10
        asked = [asyncio.create_task(ask(operator, each, wait=0.25)) for each in presented]
        await asyncio.sleep(0)  # each has begun to wait, in this same turn of the event loop
        time.sleep(0.4)  # which stands still until both limits are over
        assert await outcomes(asked) == [AuthenticationUndecided] * 20
        assert reasons(caplog) == []
    finally:
        held.release()


async def test_an_error_of_the_read_decides_nothing_and_is_told_once(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    patient: None,
) -> None:
    """Criterion 4. The text and the frames of the error hold the token."""
    caplog.set_level(logging.DEBUG)
    file.write_text(token)

    def broken(name: str, settings: Settings | None = None) -> SecretStr:
        found = token
        raise ValueError(f"cannot use {found}")

    presented = [token, "wrong"] * 10
    with monkeypatch.context() as patched:
        patched.setattr(operator_token, "read_secret", broken)
        for _ in range(2):  # and one warning for both
            found = await asyncio.gather(
                *await waiting(operator, presented), return_exceptions=True
            )
            assert {type(each) for each in found} == {AuthenticationUndecided}
            said = "".join(everything(each) for each in found if isinstance(each, BaseException))
            assert token not in said
            assert "ValueError" not in said
    assert errors(caplog) == [{"reason": ERROR, "error": "ValueError"}]
    assert (await ask(operator, token)).identity == OPERATOR_NAME

    def refused_start(self: threading.Thread) -> None:
        raise RuntimeError(f"no thread for {token}")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refused_start)
        assert await outcomes(await waiting(operator, presented)) == [AuthenticationUndecided] * 20
    assert errors(caplog)[1:] == [{"reason": ERROR, "error": "RuntimeError"}]
    assert (await ask(operator, token)).identity == OPERATOR_NAME
    for record in caplog.records:
        assert token not in JsonFormatter().format(record) + repr(record.__dict__)


def errors(caplog: pytest.LogCaptureFixture) -> list[dict[str, str]]:
    return [r.__dict__["fields"] for r in caplog.records if r.name == operator_token.__name__]


# --- criterion 6: the comparison -----------------------------------------------------------------


async def test_digests_are_compared_once_whatever_the_presented_length(
    operator: OperatorTokenAuthenticator,
    file: Path,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[Any, Any]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    file.write_text(token)
    stored = hashlib.sha256(token.encode()).digest()
    others = ["", "x", token[:-1], token + "x", "y" * MAX_CREDENTIAL_LENGTH, "\ud800"]
    for number, presented in enumerate(others, 1):
        await refused(operator, presented)
        assert len(seen) == number
    await ask(operator, token)
    assert len(seen) == len(others) + 1
    assert all(type(value) is bytes and len(value) == 32 for pair in seen for value in pair)
    assert all(b == stored for _, b in seen)
    assert seen[-1] == (stored, stored)
    file.unlink()
    await refused(operator, token)
    assert len(seen) == len(others) + 1


def test_the_module_compares_no_token_or_digest_with_an_operator() -> None:
    tree = ast.parse(inspect.getsource(operator_token))
    equalities = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare)
        and any(isinstance(op, ast.Eq | ast.NotEq | ast.In | ast.NotIn) for op in node.ops)
    ]
    # Two names of files, and two reason codes.
    assert equalities == ["secret != OPERATOR_TOKEN_SECRET", "problem != self._warned"]
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"startswith", "endswith", "strip", "casefold", "lower", "__eq__"}


# --- criterion 8: nothing leaks ------------------------------------------------------------------


def reasons(caplog: pytest.LogCaptureFixture) -> list[str]:
    records = [r for r in caplog.records if r.name == operator_token.__name__]
    assert all(r.levelno == logging.WARNING for r in records)
    assert all(r.getMessage() == "operator token not usable" for r in records)
    fields = [r.__dict__["fields"] for r in records]
    assert all(set(f) == {"reason"} for f in fields)
    return [f["reason"] for f in fields]


async def test_the_warning_is_logged_once_for_each_state(
    operator: OperatorTokenAuthenticator, file: Path, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        await refused(operator, token)
    assert reasons(caplog) == [UNAVAILABLE]
    file.write_text("short")
    for _ in range(3):
        await refused(operator, token)
    assert reasons(caplog) == [UNAVAILABLE, MALFORMED]
    file.write_text(token)
    await ask(operator, token)
    await refused(operator, "wrong")  # a usable token: a wrong credential is no warning
    assert reasons(caplog) == [UNAVAILABLE, MALFORMED]
    file.write_text("short")
    for _ in range(3):
        await refused(operator, token)
    assert reasons(caplog) == [UNAVAILABLE, MALFORMED, MALFORMED]


def everything(error: BaseException | None) -> str:
    said = ""
    while error is not None:
        said += f"{error} {error!r} {error.args!r} {getattr(error, '__notes__', '')}\n"
        error = error.__cause__ or error.__context__
    return said


async def test_no_token_digest_or_path_reaches_an_error_a_log_or_a_repr(
    operator: OperatorTokenAuthenticator,
    directory: Path,
    file: Path,
    token: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """asyncio's debug mode is on, so its own log lines about the thread's future count too."""
    caplog.set_level(logging.DEBUG)
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    monkeypatch.setattr(loop, "slow_callback_duration", 0.0)
    presented = "canary-presented-" + secrets.token_hex(16)
    unusable = "canary stored " + secrets.token_hex(16)
    said = repr(operator) + str(operator) + f"{operator:}"
    assert repr(operator) == "<OperatorTokenAuthenticator>"
    contents: list[bytes | None] = [
        None, b"", b"\xff" + token.encode(), unusable.encode(), token.encode() + b"\n\n",
        token.encode(),
    ]  # fmt: skip
    try:
        for content in contents:
            file.unlink(missing_ok=True)
            if content is not None:
                file.write_bytes(content)
            for value in (presented, presented + "\ud800", unusable):
                for call in (ask(operator, value), operator.authenticate(value)):  # and unguarded
                    with pytest.raises(AuthenticationFailed) as info:
                        await call
                    said += everything(info.value)
        said += repr(await ask(operator, token))

        release = threading.Event()  # the slow file of criterion 5

        def slow(name: str, settings: Settings | None = None) -> SecretStr:
            release.wait(30)
            return SecretStr(token)

        monkeypatch.setattr(operator_token, "read_secret", slow)
        try:
            with pytest.raises(AuthenticationFailed) as info:
                await ask(operator, presented, wait=0.05)
            said += everything(info.value)
        finally:
            release.set()
        await asyncio.sleep(0.05)
    finally:
        loop.set_debug(False)
    assert any(r.name == "asyncio" for r in caplog.records)
    assert reasons(caplog)
    formatter = JsonFormatter()
    for record in caplog.records:
        said += f"{record.getMessage()} {record.args!r} {record.__dict__.get('fields')!r}"
        said += formatter.format(record)
    for canary in (token, presented, unusable, DIRECTORY, str(directory)):
        assert canary not in said
        assert hashlib.sha256(canary.encode()).hexdigest() not in said


def test_the_names_are_the_ones_of_the_work_file() -> None:
    assert (OPERATOR_TOKEN_SECRET, OPERATOR_NAME) == ("operator_token", "operator")
