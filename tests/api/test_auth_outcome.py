"""The authentication outcome (M12-10 criterion 7): one fixed label per request, for operators
only. Every refusal stays the same 401, byte for byte. Real PostgreSQL; synthetic data only.

Since M10-19 a caller signs in with a token that has a line in the caller tokens file
(``brain.core.caller_tokens``), which the entry points pass as the authenticator. The adapters here
are stand-ins for one, to reach every outcome.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import httpx
import psycopg
import pytest

from brain.api import auth_outcome, run_identity
from brain.core.identity import AuthenticationFailed, AuthenticationUndecided, Caller
from tests.api.limit_support import RUN, Limited, deep_strings, fields, limited
from tests.api.run_support import (
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    new_service,
    new_source,
    raw,
)

pytestmark = pytest.mark.anyio

AConn = psycopg.AsyncConnection[Any]
CANARY = "LEAK-CANARY-M12-10-outcome"
TOKEN = "outcome-token-7Hq2"  # what every adapter-facing row presents (a b64token)
HOUR = timedelta(hours=1)


@pytest.fixture(autouse=True)
def info_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)


def caller(kind: Any = "service", identity: str = "indexer", delta: timedelta = HOUR) -> Caller:
    return Caller(kind, identity, datetime.now(UTC) + delta)


def forged(kind: str, identity: str) -> Caller:
    """A Caller that skipped validation, as if the guard had let it through."""
    made = object.__new__(Caller)
    object.__setattr__(made, "kind", kind)
    object.__setattr__(made, "identity", identity)
    object.__setattr__(made, "expires_at", datetime.now(UTC) + HOUR)
    return made


class Answers:
    """An adapter that answers with what ``answer`` gives or raises."""

    def __init__(self, answer: Callable[[], Any]) -> None:
        self.answer = answer

    async def authenticate(self, credentials: str) -> Caller:
        result: Caller = self.answer()
        return result


def raises(error: BaseException) -> Callable[[], Any]:
    def answer() -> Any:
        raise error

    return answer


class Stalls:
    async def authenticate(self, credentials: str) -> Caller:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class SwallowsAndAnswersLate:
    async def authenticate(self, credentials: str) -> Caller:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(10)
        return caller()


class SubCaller(Caller):
    pass


def records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "authentication"]


def outcomes(harness: Limited) -> dict[str, float]:
    counted = harness.counted("brain_api_authentications_total")
    return {dict(labels)["outcome"]: value for labels, value in counted.items()}


def assert_clean(
    harness: Limited, response: httpx.Response, caplog: pytest.LogCaptureFixture, *secrets: str
) -> None:
    formatter = logging.Formatter()
    texts = [formatter.format(r) + repr(r.__dict__) for r in caplog.records]
    samples = repr(harness.metrics.samples())
    state = deep_strings(harness.limiter) + deep_strings(harness.metrics)
    for secret in (CANARY, *secrets):
        assert secret not in response.text
        assert secret.encode() not in b"".join(k + v for k, v in response.headers.raw)
        assert all(secret not in text for text in texts)
        assert secret not in samples
        assert all(secret not in text for text in state)


Row = tuple[str, Callable[[Limited, pytest.MonkeyPatch], Any], list[tuple[str, str]], str]


def _adapter(answer: Callable[[], Any]) -> Callable[[Limited, pytest.MonkeyPatch], Any]:
    def setup(harness: Limited, monkeypatch: pytest.MonkeyPatch) -> Any:
        harness.authenticator.inner = Answers(answer)

    return setup


def _with(adapter: Any, timeout: float | None = None) -> Callable[[Limited, Any], Any]:
    def setup(harness: Limited, monkeypatch: pytest.MonkeyPatch) -> Any:
        harness.authenticator.inner = adapter
        if timeout is not None:
            harness.configure(authentication_timeout=timeout)

    return setup


def _forged_user(harness: Limited, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def guard(*args: Any, **kwargs: Any) -> Caller:
        return forged("user", "not a directory identity")

    monkeypatch.setattr(run_identity, "authenticate", guard)


def _unconfigured(harness: Limited, monkeypatch: pytest.MonkeyPatch) -> Any:
    harness.configure(authenticator=None)


def _nothing(harness: Limited, monkeypatch: pytest.MonkeyPatch) -> Any:
    return None


BEARER = [("Authorization", f"Bearer {TOKEN}")]
REFUSED: list[Row] = [
    ("no header", _nothing, [], "no_credentials"),
    ("two headers", _nothing, BEARER + BEARER, "no_credentials"),
    ("basic", _nothing, [("Authorization", "Basic eA==")], "no_credentials"),
    ("4097 characters", _nothing, [("Authorization", f"Bearer {'a' * 4097}")], "no_credentials"),
    ("refused", _adapter(raises(AuthenticationFailed("no"))), BEARER, "rejected"),
    ("expired", _adapter(lambda: caller(delta=-HOUR)), BEARER, "rejected"),
    ("user not in the directory", _forged_user, BEARER, "rejected"),
    ("raises", _adapter(raises(RuntimeError(CANARY))), BEARER, "error"),
    ("returns None", _adapter(lambda: None), BEARER, "error"),
    (
        "returns a subclass",
        _adapter(lambda: SubCaller("service", "x", datetime.now(UTC) + HOUR)),
        BEARER,
        "error",
    ),
    ("returns a dict", _adapter(lambda: {"kind": "service", "identity": CANARY}), BEARER, "error"),
    ("returns an altered caller", _adapter(lambda: forged("service", "")), BEARER, "error"),
    ("blocks past the time-out", _with(Stalls(), 0.05), BEARER, "timeout"),
    ("answers late", _with(SwallowsAndAnswersLate(), 0.05), BEARER, "timeout"),
    (
        "nobody has judged",
        _adapter(raises(AuthenticationUndecided(CANARY))),
        BEARER,
        "undecided",
    ),
    ("unconfigured", _unconfigured, BEARER, "unconfigured"),
]


class Recorded(auth_outcome.Observer):
    made: ClassVar[list[auth_outcome.Observer]] = []

    def __init__(self, adapter: Any) -> None:
        super().__init__(adapter)
        Recorded.made.append(self)


@pytest.mark.parametrize(
    ("setup", "headers", "outcome"), [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED]
)
async def test_every_refusal_has_its_own_outcome_and_one_of_two_answers(
    db_url: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    setup: Callable[[Limited, pytest.MonkeyPatch], Any],
    headers: list[tuple[str, str]],
    outcome: str,
) -> None:
    reference = limited(db_url)
    expected = raw(await reference.get(RUN))
    caplog.clear()
    Recorded.made = []
    monkeypatch.setattr(auth_outcome, "Observer", Recorded)
    harness = limited(db_url)
    setup(harness, monkeypatch)
    response = await harness.get(RUN, headers=headers)
    if outcome in ("timeout", "undecided"):  # nobody judged the token (M10-19 decision 5)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert "www-authenticate" not in response.headers
    else:
        assert raw(response) == expected
        assert response.content == UNAUTHORIZED_BODY
    logged = records(caplog)
    assert [(r.name, fields(r)["outcome"]) for r in logged] == [("brain.api.run_identity", outcome)]
    assert response.headers["X-Request-ID"]
    assert outcomes(harness) == {outcome: 1.0}
    assert all(fields(r)["client_bucket"] == "peer" for r in logged)
    assert_clean(harness, response, caplog, TOKEN)
    for observer in Recorded.made:
        assert TOKEN not in repr(observer)
        assert TOKEN not in repr(vars(observer))


async def test_ok_and_the_400s_keep_the_answers_as_built(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    harness = limited(db_url)
    token = harness.service_token("indexer")
    response = await harness.get(RUN, token)
    assert response.status_code == 200
    assert response.json() == {"kind": "service"}
    assert outcomes(harness) == {"ok": 1.0}
    # A malformed X-Brain-Sources: 400, the outcome ok and the token given back.
    bad = [("X-Brain-Sources", "not-a-uuid")]
    for _ in range(12):  # more than the failure burst: none of them keeps a token
        assert (await harness.get(RUN, token, headers=bad)).status_code == 400
    assert outcomes(harness) == {"ok": 13.0}
    assert (await harness.get(RUN, token)).status_code == 200

    async def guard(*args: Any, **kwargs: Any) -> Caller:
        return forged("user", "not a directory identity")

    monkeypatch.setattr(run_identity, "authenticate", guard)
    assert (await harness.get(RUN, token, headers=bad)).status_code == 400
    assert outcomes(harness)["ok"] == 15.0
    assert (await harness.get(RUN, token)).status_code == 401
    assert outcomes(harness)["rejected"] == 1.0
    assert len(records(caplog)) == 16
    assert_clean(harness, response, caplog, token)


async def test_each_request_records_exactly_one_outcome(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    harness = limited(db_url)
    cases: list[str | None] = [None, "wrong", harness.user_token(), "wrong"]
    for token in cases:
        await harness.get(RUN, token)
    assert [fields(r)["outcome"] for r in records(caplog)] == [
        "no_credentials",
        "rejected",
        "ok",
        "rejected",
    ]


class CancelledInAdapter:
    def __init__(self) -> None:
        self.entered = asyncio.Event()

    async def authenticate(self, credentials: str) -> Caller:
        self.entered.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise asyncio.CancelledError("raised by the adapter") from None
        return caller()


async def test_a_cancellation_in_the_adapter_propagates_and_is_not_ok(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    adapter = CancelledInAdapter()
    harness = limited(db_url, authenticator=adapter)
    task = asyncio.create_task(harness.get(RUN, "any-token"))
    await adapter.entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "ok" not in outcomes(harness)
    assert all(fields(r)["outcome"] != "ok" for r in records(caplog))


async def test_the_observer_returns_and_raises_what_the_adapter_did() -> None:
    answer = caller()
    observer = auth_outcome.Observer(Answers(lambda: answer))
    assert await observer.authenticate(TOKEN) is answer
    error = RuntimeError(CANARY)
    raising = auth_outcome.Observer(Answers(raises(error)))
    with pytest.raises(RuntimeError) as raised:
        await raising.authenticate(TOKEN)
    assert raised.value is error
    assert raising.outcome() == "error"
    refused = AuthenticationFailed("no")
    refusing = auth_outcome.Observer(Answers(raises(refused)))
    with pytest.raises(AuthenticationFailed) as denied:
        await refusing.authenticate(TOKEN)
    assert denied.value is refused
    assert refusing.outcome() == "rejected"
    undecided = auth_outcome.Observer(Answers(raises(AuthenticationUndecided("no"))))
    with pytest.raises(AuthenticationUndecided):
        await undecided.authenticate(TOKEN)
    assert undecided.outcome() == "undecided"
    assert auth_outcome.Observer(Answers(lambda: None)).outcome() == "no_credentials"
    assert {
        "ok",
        "no_credentials",
        "rejected",
        "error",
        "timeout",
        "undecided",
        "unconfigured",
    } == auth_outcome.OUTCOMES
