"""Who is an operator, and the fixed answers (M12-1 criterion 3, decisions 2 and 3).

Real PostgreSQL, the fake authenticator, synthetic names only. One test per row of the table, then
the byte-identity of each status, the borrow counts of phase one, the cache, exact names and the
check of ``BRAIN_OPERATOR_IDENTITIES`` when the app is built.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from brain.api.app import create_app
from brain.core import service_identities
from brain.core.identity import (
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
    CallerAuthenticator,
)
from brain.operations import operator_access
from brain.operations.app import create_operator_app
from tests.operations.support import (
    FORBIDDEN_BODY,
    HOUR,
    OPERATOR,
    REQUEST_ID,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    Harness,
    build,
    fetch,
    operator,
    raw,
    settings,
)

pytestmark = pytest.mark.anyio
CANARY = "canary-of-an-adapter"


class Raising:
    async def authenticate(self, credentials: str) -> Caller:
        raise RuntimeError("adapter down")


class Stalling:
    async def authenticate(self, credentials: str) -> Caller:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class Late:
    """Swallows the guard's cancellation and answers after the deadline: with the operator, or with
    the error that it was made with."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def authenticate(self, credentials: str) -> Caller:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        if self.error is not None:
            raise self.error
        return Caller("service", OPERATOR, datetime.now(UTC) + HOUR)


class Undecided:
    async def authenticate(self, credentials: str) -> Caller:
        raise AuthenticationUndecided(CANARY)


@pytest.fixture
def short_auth_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_access, "authentication_timeout_seconds", 0.05)


def assert_401(response: httpx.Response) -> None:
    assert response.status_code == 401
    assert response.content == UNAUTHORIZED_BODY
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"] == REQUEST_ID


def assert_403(response: httpx.Response) -> None:
    assert response.status_code == 403
    assert response.content == FORBIDDEN_BODY
    assert response.headers["cache-control"] == "no-store"
    assert "www-authenticate" not in response.headers


async def test_missing_or_malformed_credentials_are_401_without_a_borrow(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    harness = build(db_url)
    token = harness.token()
    answers = [
        await harness.get(),
        await harness.get(headers=[("Authorization", f"Bearer {token}")] * 2),
        await harness.get(headers=[("Authorization", "Basic x")]),
        await harness.get("a" * 5000),
        await harness.get(headers=[("Authorization", f"Bearer  {token}")]),
    ]
    for response in answers:
        assert_401(response)
        assert raw(response) == raw(answers[0])
    assert harness.connections.borrows == 0
    assert (await harness.get(token)).status_code == 200  # control


async def test_adapter_refusal_and_failure_and_an_expired_caller_are_401(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    harnesses = [
        build(db_url),  # refuses: an unknown token
        build(db_url, authenticator=Raising()),
    ]
    answers = [await h.get("not-a-known-token") for h in harnesses]
    expired = build(db_url)
    expired_token = expired.fake.issue("service", OPERATOR, timedelta(microseconds=1))
    await asyncio.sleep(0.01)
    answers.append(await expired.get(expired_token))
    for response in answers:
        assert_401(response)
        assert raw(response) == raw(answers[0])
    assert all(h.connections.borrows == 0 for h in [*harnesses, expired])


async def test_a_token_that_nobody_judged_in_time_is_one_503_whatever_the_token(
    db_url: str, aconn: AConn, short_auth_timeout: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A late caller, a late refusal and a late error have the same bytes: the difference would
    tell whether the token is right (M12-103 decision 2)."""
    caplog.set_level(logging.INFO)
    await operator(aconn)
    adapters: list[CallerAuthenticator] = [
        Undecided(),
        Stalling(),
        Late(),
        Late(AuthenticationFailed("authentication failed")),
        Late(RuntimeError(CANARY)),
    ]
    harnesses = [build(db_url, authenticator=each) for each in adapters]
    answers = [await h.get("not-a-known-token") for h in harnesses]
    for response in answers:
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert response.headers["cache-control"] == "no-store"
        assert "www-authenticate" not in response.headers
        assert raw(response) == raw(answers[0])
        assert CANARY not in str(raw(response))
    assert all(h.connections.borrows == 0 for h in harnesses)
    # One record of the check for each, and no warning, which a flood would fill the log with.
    records = [r for r in caplog.records if r.name == "brain.operations.access"]
    assert [(r.levelno, r.getMessage(), r.__dict__["fields"]) for r in records] == [
        (logging.INFO, "operator refused", {"status": 503, "door": "console"})
    ] * len(adapters)
    assert CANARY not in caplog.text + "".join(repr(r.__dict__) for r in caplog.records)


async def test_the_read_api_answers_an_undecided_token_with_its_503(caplog: Any) -> None:
    """Nobody judged it, so it is not a refused one (M10-19 decision 5); an adapter that fails
    otherwise still refuses."""
    caplog.set_level(logging.DEBUG)
    answers = []
    for adapter in (Raising(), Undecided()):
        app = create_app(settings(), checks={}, authenticator=adapter)
        sent = [("X-Request-ID", REQUEST_ID), ("Authorization", f"Bearer {'a' * 40}")]
        answers.append(await fetch(app, f"/related/{uuid4()}", sent))
    assert [(r.status_code, r.content) for r in answers] == [
        (401, UNAUTHORIZED_BODY),
        (503, UNAVAILABLE_BODY),
    ]
    assert "www-authenticate" not in answers[1].headers
    assert CANARY not in caplog.text + "".join(str(raw(r)) for r in answers)


async def test_no_authenticator_is_401(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    harness = build(db_url)
    token = harness.token()
    app = create_operator_app(settings(), connections=harness.connections)
    response = await Harness(app, harness.fake, harness.connections, harness.clock).get(token)
    assert_401(response)
    assert harness.connections.borrows == 0


async def test_a_user_caller_is_403_without_a_borrow(db_url: str, aconn: AConn) -> None:
    # A user whose identity equals a listed, enabled service name is still no operator.
    await operator(aconn)
    harness = build(db_url)
    for identity in (OPERATOR, "alice"):
        assert_403(await harness.get(harness.token("user", identity)))
    assert harness.connections.borrows == 0


async def test_an_unlisted_service_is_403_without_a_borrow(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    await operator(aconn, "other-service")
    harness = build(db_url)
    assert_403(await harness.get(harness.token("service", "other-service")))
    assert harness.connections.borrows == 0


async def test_a_listed_service_with_no_stored_identity_is_403(db_url: str) -> None:
    harness = build(db_url)
    assert_403(await harness.get(harness.token()))
    assert harness.connections.borrows == 1


async def test_a_listed_service_whose_identity_is_disabled_is_403(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn, enabled=False)
    harness = build(db_url)
    assert_403(await harness.get(harness.token()))


async def test_an_app_with_no_operator_identities_refuses_every_caller(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    listed = build(db_url)
    empty = build(db_url, fake=listed.fake, operator_identities=[])
    token = listed.token()
    assert (await listed.get(token)).status_code == 200
    assert_403(await empty.get(token))
    assert empty.connections.borrows == 0


async def test_a_listed_enabled_service_gets_the_metrics(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    harness = build(db_url)
    response = await harness.get(harness.token())
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert "# TYPE brain_operator_scrape_duration_seconds gauge" in response.text


async def test_each_refusal_is_byte_identical_whatever_the_reason(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    await operator(aconn, "disabled-ops", enabled=False)
    harness = build(db_url, operator_identities=[OPERATOR, "disabled-ops", "missing-ops"])
    forbidden = [
        await harness.get(harness.token("user", "alice")),
        await harness.get(harness.token("service", "unlisted")),
        await harness.get(harness.token("service", "disabled-ops")),
        await harness.get(harness.token("service", "missing-ops")),
    ]
    for response in forbidden:
        assert_403(response)
        assert raw(response) == raw(forbidden[0])


async def test_a_disable_between_scrapes_is_seen_even_with_the_cache_warm(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    harness = build(db_url, operator_metrics_cache_seconds=300)
    token = harness.token()
    first = await harness.get(token)
    assert first.status_code == 200
    assert (await harness.get(token)).content == first.content  # served from the cache
    await operator(aconn, enabled=False)
    assert_403(await harness.get(token))


async def test_names_are_compared_exactly(db_url: str, aconn: AConn) -> None:
    # Configuration names are checked when the app is built, so a listed name that differs only
    # by case, space or compatibility form cannot be configured (next test); here the comparison
    # itself is checked against such a set, built without that check.
    await operator(aconn)
    fake = build(db_url).fake
    token = fake.issue("service", OPERATOR, HOUR)
    variants = frozenset(
        {OPERATOR.upper(), f"{OPERATOR} ", "\uff4f\uff50\uff53-monitor", OPERATOR[:-1]}
    )
    with pytest.raises(HTTPException) as refused:
        await operator_access.authenticate_operator(fake, [f"Bearer {token}"], variants, "console")
    assert refused.value.status_code == 403
    name = await operator_access.authenticate_operator(
        fake, [f"Bearer {token}"], frozenset({OPERATOR}), "console"
    )
    assert name == OPERATOR


@pytest.mark.parametrize(
    "name",
    [
        "Ops-monitor",
        "ops-monitor ",
        " ops-monitor",
        "\uff4f\uff50\uff53-monitor",
        "",
        "service:ops",
    ],
)
def test_an_invalid_operator_name_stops_the_build_with_fixed_text(name: object) -> None:
    with pytest.raises(operator_access.InvalidOperatorIdentities) as refused:
        create_operator_app(settings(operator_identities=[OPERATOR, name]))
    assert str(refused.value) == "an operator identity is not a valid service name"
    assert refused.value.__cause__ is None
    assert refused.value.__context__ is None


def test_operator_identities_hold_at_most_32_names() -> None:
    names = [f"ops-{i}" for i in range(33)]
    with pytest.raises(ValidationError):
        settings(operator_identities=names)
    assert len(settings(operator_identities=names[:32]).operator_identities) == 32


class LoadFailed(RuntimeError):
    """Not ``UnknownServiceIdentity``: the identity read itself failed (synthetic)."""


async def test_a_failing_identity_load_is_the_fixed_503_logged_by_class_only(
    db_url: str,
    aconn: AConn,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await operator(aconn)
    canary = "canary-load-failure-7f3a"

    async def failing(conn: object, name: str) -> object:
        raise LoadFailed(canary)

    harness = build(db_url)
    token = harness.token()
    baseline = await harness.get(token)
    assert baseline.status_code == 200  # control: the real load lets the operator in
    monkeypatch.setattr(service_identities, "load", failing)
    with caplog.at_level(logging.DEBUG):
        answers = [await harness.get(token), await harness.get(token)]
    for response in answers:
        assert response.status_code == 503
        assert response.content == UNAVAILABLE_BODY
        assert response.headers["cache-control"] == "no-store"
        assert "www-authenticate" not in response.headers
        assert raw(response) == raw(answers[0])
    logged = caplog.text + "".join(repr(r.__dict__) for r in caplog.records)
    assert canary not in logged
    assert all(r.exc_info is None for r in caplog.records)
    unavailable = [r for r in caplog.records if r.getMessage() == "operator request unavailable"]
    assert [r.__dict__["fields"] for r in unavailable] == [{"error": "LoadFailed"}] * 2
    assert not [r for r in caplog.records if r.getMessage() == "operator refused"]
