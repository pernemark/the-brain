"""Run identity failures (M03-3 amendments M02-9 2 to 5 and M02-10 1 to 4), real PostgreSQL.

Adapters and the database fail in every way the amendments name; each failure gives one fixed
answer, no ``RunContext``, and no trace of the failure's text in a body, a header or a log record.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from brain.api import run_identity
from brain.core import service_identities
from brain.core.identity import MAX_CREDENTIAL_LENGTH, Caller, DirectoryIdentity
from brain.core.principals import Principal, Subject, parse_principal
from brain.core.service_identities import ServiceIdentity
from brain.permissions import evaluator
from brain.permissions.scope_policy import Entitlement
from tests.api.run_support import (
    TEAM_A,
    TEAM_B,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    build,
    new_service,
    new_source,
    raw,
)

pytestmark = pytest.mark.anyio

CANARY = "canary-7f3a9c-secret-text"


@pytest.fixture(autouse=True)
def debug_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)


def assert_no_canary(response: httpx.Response, records: list[logging.LogRecord]) -> None:
    """The canary is in no body, header or log record (message, fields or exception chain)."""
    assert CANARY not in response.text
    assert CANARY.encode() not in b"".join(k + v for k, v in response.headers.raw)
    formatter = logging.Formatter()
    for record in records:
        text = formatter.format(record)  # includes the exception and its chain, if any
        assert CANARY not in text, record.name
        assert CANARY not in repr(record.__dict__), record.name


def canary_error() -> RuntimeError:
    """An error with the canary in its text and in its (suppressed) context."""
    try:
        raise KeyError(CANARY)
    except KeyError:
        error = RuntimeError(CANARY)
        error.__context__ = KeyError(CANARY)
        error.__suppress_context__ = True
        return error


class RaisingAuthenticator:
    async def authenticate(self, credentials: str) -> Caller:
        raise canary_error()


class RaisingMapping:
    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        raise canary_error()


def raising_connections() -> run_identity.ConnectionFactory:
    @asynccontextmanager
    async def connect() -> AsyncIterator[AConn]:
        raise psycopg.OperationalError(CANARY)
        yield  # pragma: no cover

    return connect


class RaisingCursorConnection:
    """A connection whose every statement fails with the canary in the driver's text."""

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise psycopg.errors.InternalError(CANARY)


def raising_statements() -> run_identity.ConnectionFactory:
    @asynccontextmanager
    async def connect() -> AsyncIterator[Any]:
        yield RaisingCursorConnection()

    return connect


# --- M02-9 4 and M02-10 5: no exception text anywhere ------------------------------------------


async def test_authenticator_error_text_is_nowhere(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    harness = build(db_url, authenticator=RaisingAuthenticator())
    response = await harness.get("some-token")
    assert response.status_code == 401
    assert response.content == UNAUTHORIZED_BODY
    assert_no_canary(response, caplog.records)


async def test_mapping_error_text_is_nowhere(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await new_source(aconn)
    harness = build(db_url, mapping_provider=RaisingMapping())
    response = await harness.get(harness.user_token())
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
    assert harness.seen == []
    assert_no_canary(response, caplog.records)


@pytest.mark.parametrize("kind", ["user", "service"])
@pytest.mark.parametrize("factory", [raising_connections, raising_statements])
async def test_database_error_text_is_nowhere_and_503(
    db_url: str,
    aconn: AConn,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    factory: Any,
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    harness = build(db_url, connections=factory())
    token = harness.user_token() if kind == "user" else harness.service_token("indexer")
    response = await harness.get(token)
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
    assert harness.seen == []
    assert_no_canary(response, caplog.records)
    # Logged: the class name only.
    logged = [r for r in caplog.records if r.name == "brain.api.run_identity"]
    assert logged
    assert all(r.exc_info is None for r in logged)


# --- M02-9 2: stored identities that no longer load ---------------------------------------------


@pytest.mark.parametrize(
    "stored",
    ["Public", "not-a-principal", "fake:team/a\u034f", "fake:Team/a", "fake:team/a\u0301"],
)
async def test_invalid_stored_principal_gives_503(db_url: str, aconn: AConn, stored: str) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    # Behind the module's back: the table's checks do not refuse these values.
    await aconn.execute(
        "UPDATE service_identity_principals SET principal = %s WHERE name = 'indexer'", (stored,)
    )
    harness = build(db_url)
    response = await harness.get(harness.service_token("indexer"))
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
    assert harness.seen == []


async def test_reserved_stored_principal_gives_503(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    await aconn.execute(
        "ALTER TABLE service_identity_principals "
        "DROP CONSTRAINT service_identity_principals_not_reserved"
    )
    for stored in ("public", "user:id/alice", "service:name/other"):
        await aconn.execute(
            "UPDATE service_identity_principals SET principal = %s WHERE name = 'indexer'",
            (stored,),
        )
        harness = build(db_url)
        response = await harness.get(harness.service_token("indexer"))
        assert response.content == UNAVAILABLE_BODY, stored
        assert harness.seen == []


async def test_any_other_load_error_gives_503(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])

    async def broken(conn: AConn, name: str) -> ServiceIdentity:
        raise LookupError(CANARY)

    monkeypatch.setattr(service_identities, "load", broken)
    harness = build(db_url)
    response = await harness.get(harness.service_token("indexer"))
    assert response.content == UNAVAILABLE_BODY
    assert response.status_code == 503


# --- M02-9 3: callers as authenticated ----------------------------------------------------------


def forged_caller(kind: str, identity: str) -> Caller:
    """A Caller that skipped validation, as if the guard had let it through."""
    caller = object.__new__(Caller)
    object.__setattr__(caller, "kind", kind)
    object.__setattr__(caller, "identity", identity)
    object.__setattr__(caller, "expires_at", datetime.now(UTC) + timedelta(hours=1))
    return caller


@pytest.mark.parametrize(
    ("kind", "identity"),
    [
        ("user", "ali ce"),
        ("user", ""),
        ("user", "a\u200bb"),
        ("admin", "alice"),
        ("public", "alice"),
    ],
)
async def test_a_caller_the_run_cannot_use_is_401(
    db_url: str, monkeypatch: pytest.MonkeyPatch, kind: str, identity: str
) -> None:
    async def forged(*args: Any, **kwargs: Any) -> Caller:
        return forged_caller(kind, identity)

    monkeypatch.setattr(run_identity, "authenticate", forged)
    harness = build(db_url)
    response = await harness.get("any-token")
    assert response.status_code == 401
    assert response.content == UNAUTHORIZED_BODY
    assert harness.seen == []
    assert harness.mapping.calls == 0


@pytest.mark.parametrize(
    "name",
    [
        "Indexer",
        "indexer ",
        " indexer",
        "\uff49\uff4e\uff44\uff45\uff58\uff45\uff52",
        "indexer\u200b",
    ],
)
async def test_service_name_is_used_exactly_as_authenticated(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])

    async def forged(*args: Any, **kwargs: Any) -> Caller:
        return forged_caller("service", name)

    monkeypatch.setattr(run_identity, "authenticate", forged)
    harness = build(db_url)
    response = await harness.get("any-token")
    assert response.status_code == 403
    assert harness.seen == []


# --- M02-9 5: the guards at the API -------------------------------------------------------------


class LateAuthenticator:
    """Swallows the cancellation and answers with a valid caller after the deadline."""

    def __init__(self) -> None:
        self.answered = False

    async def authenticate(self, credentials: str) -> Caller:
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(10)
        self.answered = True
        return Caller("user", "alice", datetime.now(UTC) + timedelta(hours=1))


class LateMapping:
    def __init__(self) -> None:
        self.answered = False

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(10)
        self.answered = True
        return frozenset({parse_principal(TEAM_A)})


async def test_late_authenticator_answer_is_503(db_url: str) -> None:
    late = LateAuthenticator()
    harness = build(db_url, authenticator=late)
    harness.configure(authentication_timeout=0.05)
    response = await harness.get("some-token")
    assert late.answered
    assert response.status_code == 503  # nobody judged the token (M10-19 decision 5)
    assert response.content == UNAVAILABLE_BODY
    assert harness.seen == []


async def test_late_mapping_answer_is_503(db_url: str, aconn: AConn) -> None:
    await new_source(aconn)
    late = LateMapping()
    harness = build(db_url, mapping_provider=late)
    harness.configure(mapping_timeout=0.05)
    response = await harness.get(harness.user_token())
    assert late.answered
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
    assert harness.seen == []


async def test_overlong_token_is_401_without_calling_the_authenticator(db_url: str) -> None:
    harness = build(db_url)
    at_limit = await harness.get("a" * MAX_CREDENTIAL_LENGTH)
    assert at_limit.status_code == 401
    assert harness.authenticator.calls == 1  # reached the adapter, which refused it
    over = await harness.get("a" * (MAX_CREDENTIAL_LENGTH + 1))
    assert raw(over) == raw(at_limit)
    assert harness.authenticator.calls == 1


# --- M02-10 1: the subject in RunContext --------------------------------------------------------


async def test_user_subject_is_the_one_the_entitlement_was_built_from(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    await new_source(aconn)
    passed: list[Subject] = []
    real = evaluator.user_entitlement

    async def spy(conn: AConn, subject: Subject) -> Entitlement:
        passed.append(subject)
        return await real(conn, subject)

    monkeypatch.setattr(evaluator, "user_entitlement", spy)
    harness = build(db_url)
    assert (await harness.get(harness.user_token())).status_code == 200
    ctx = harness.seen[0]
    assert ctx.subject is passed[0]
    assert ctx.subject == Subject("user", "alice", [parse_principal(TEAM_A)])
    assert ctx.scope.principals == ctx.subject.principals


async def test_service_subject_is_the_identity_subject(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    passed: list[ServiceIdentity] = []
    real = evaluator.service_entitlement

    async def spy(conn: AConn, identity: ServiceIdentity) -> Entitlement:
        passed.append(identity)
        return await real(conn, identity)

    monkeypatch.setattr(evaluator, "service_entitlement", spy)
    harness = build(db_url)
    assert (await harness.get(harness.service_token("indexer"))).status_code == 200
    ctx = harness.seen[0]
    assert ctx.subject == passed[0].subject()
    assert ctx.subject == Subject("service", "indexer", [parse_principal(TEAM_B)])
    assert ctx.scope.principals == ctx.subject.principals


async def test_entitlement_with_other_principals_is_503(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await new_source(aconn)

    async def wider(conn: AConn, subject: Subject) -> Entitlement:
        return Entitlement(frozenset({source}), subject.principals | {parse_principal(TEAM_B)})

    monkeypatch.setattr(evaluator, "user_entitlement", wider)
    harness = build(db_url)
    response = await harness.get(harness.user_token())
    assert response.content == UNAVAILABLE_BODY
    assert harness.seen == []


# --- M02-10 2: errors from the entitlement functions --------------------------------------------


async def test_wrong_kind_entitlement_call_is_503(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    user_entitlement = evaluator.user_entitlement

    async def wrong_kind(conn: AConn, identity: Any) -> Entitlement:
        return await user_entitlement(conn, identity.subject())  # a service subject: ValueError

    async def wrong_type(conn: AConn, subject: Any) -> Entitlement:
        return await evaluator.service_entitlement(conn, subject)  # not a ServiceIdentity

    monkeypatch.setattr(evaluator, "service_entitlement", wrong_kind)
    harness = build(db_url)
    service = await harness.get(harness.service_token("indexer"))
    assert service.status_code == 503
    assert service.content == UNAVAILABLE_BODY
    monkeypatch.undo()
    monkeypatch.setattr(evaluator, "user_entitlement", wrong_type)
    user = await harness.get(harness.user_token())
    assert raw(user) == raw(service)
    assert harness.seen == []


# --- M02-10 4: exact types from identity adapters -----------------------------------------------


class ForeignZone(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return CANARY


class ForeignExpiryAuthenticator:
    def __init__(self, tamper: bool) -> None:
        self.tamper = tamper

    async def authenticate(self, credentials: str) -> Caller:
        later = datetime.now(UTC) + timedelta(hours=1)
        if not self.tamper:
            return Caller("user", "alice", later.replace(tzinfo=ForeignZone()))
        caller = Caller("user", "alice", later)
        object.__setattr__(caller, "expires_at", later.replace(tzinfo=ForeignZone()))
        return caller


@pytest.mark.parametrize("tamper", [False, True])
async def test_foreign_tzinfo_expiry_is_401(
    db_url: str, caplog: pytest.LogCaptureFixture, tamper: bool
) -> None:
    harness = build(db_url, authenticator=ForeignExpiryAuthenticator(tamper))
    response = await harness.get("some-token")
    assert response.status_code == 401
    assert response.content == UNAUTHORIZED_BODY
    assert harness.seen == []
    assert_no_canary(response, caplog.records)


async def test_stdlib_timezone_expiry_is_accepted(db_url: str) -> None:
    class OffsetAuthenticator:
        async def authenticate(self, credentials: str) -> Caller:
            zone = timezone(timedelta(hours=2))
            return Caller("user", "alice", datetime.now(zone) + timedelta(hours=1))

    harness = build(db_url, authenticator=OffsetAuthenticator())
    assert (await harness.get("some-token")).status_code == 200


# --- M02-10 3: one external answer, nothing per reason in the logs ------------------------------


async def test_dropped_sources_leave_no_reason_in_logs_or_headers(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    disabled = await new_source(aconn, enabled=False)
    harness = build(db_url)
    token = harness.user_token()
    await harness.get(token, sources=str(disabled))
    first = [(r.name, r.levelname, r.getMessage()) for r in caplog.records]
    seen_first = list(caplog.records)
    caplog.clear()
    await harness.get(token, sources=str(UUID(int=1)))  # never existed
    second = [(r.name, r.levelname, r.getMessage()) for r in caplog.records]
    assert first == second
    for record in seen_first + list(caplog.records):
        text = repr(record.__dict__)
        for reason in ("no_evidence", "deleted", "out_of_scope", "disabled", str(disabled)):
            assert reason not in text
