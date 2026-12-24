"""Run identity and scope intersection (M03-3 criteria 1 to 8), real PostgreSQL, fake adapters.

Every request goes through ``create_app`` plus the test-only route of ``tests.api.run_support``.
Synthetic data only.
"""

from __future__ import annotations

import inspect
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest

from brain.api import app as app_module
from brain.api.app import create_app
from brain.api.run_identity import run_context
from brain.config import Settings
from brain.core.principals import Subject, parse_principal
from brain.testing import services
from brain.testing.fake_identity import FakeMappingProvider
from brain.testing.postgres import temporary_database
from tests.api.run_support import (
    FORBIDDEN_BODY,
    HOUR,
    INVALID_SOURCES_BODY,
    REQUEST_ID,
    TEAM_A,
    TEAM_B,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    Clock,
    build,
    ids,
    new_service,
    new_source,
    raw,
    set_enabled,
)

pytestmark = pytest.mark.anyio

ALICE = sorted([TEAM_A, "user:id/alice"])


def assert_refused(response: httpx.Response, status: int, body: bytes) -> None:
    assert response.status_code == status
    assert response.content == body
    expected = {"cache-control", "content-length", "content-type", "x-request-id"}
    assert response.headers["cache-control"] == "no-store"
    if status == 401:
        expected.add("www-authenticate")
        assert response.headers["www-authenticate"] == "Bearer"
    assert set(response.headers.keys()) == expected


# --- criterion 1: credentials only from Authorization: Bearer ---------------------------------


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        [("Authorization", "")],
        [("Authorization", "Bearer")],
        [("Authorization", "Bearer ")],
        [("Authorization", "Basic dXNlcjpwdw==")],
        [("Authorization", "Token abc")],
        [("Authorization", "Bearer a b")],
        [("Authorization", "Bearer  abc")],
        [("Authorization", "Bearer abc ")],
        [("Authorization", "Bearer\tabc")],
        [("Authorization", "Bearer a=b")],
        [("Authorization", "Bearer a,b")],
        [("Authorization", "Bearerabc")],
    ],
)
async def test_missing_or_malformed_authorization_is_401(
    db_url: str, authorization: list[tuple[str, str]] | None
) -> None:
    harness = build(db_url)
    response = await harness.get(headers=authorization)
    assert_refused(response, 401, UNAUTHORIZED_BODY)
    assert harness.authenticator.calls == 0
    assert harness.seen == []


async def test_non_ascii_authorization_is_401(db_url: str) -> None:
    harness = build(db_url)
    token = harness.user_token()
    transport = httpx.ASGITransport(app=harness.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/_test/run",
            headers=[
                (b"X-Request-ID", REQUEST_ID.encode()),
                (b"Authorization", b"Bearer " + token.encode() + b"\xe9"),
            ],
        )
    assert_refused(response, 401, UNAUTHORIZED_BODY)
    assert harness.authenticator.calls == 0


async def test_two_authorization_headers_are_401_even_if_both_valid(db_url: str) -> None:
    harness = build(db_url)
    token = harness.user_token()
    response = await harness.get(
        headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")]
    )
    assert_refused(response, 401, UNAUTHORIZED_BODY)
    assert harness.seen == []


async def test_scheme_is_case_insensitive_and_a_valid_token_runs(db_url: str) -> None:
    harness = build(db_url)
    token = harness.user_token()
    for scheme in ("Bearer", "bearer", "BEARER"):
        response = await harness.get(headers=[("Authorization", f"{scheme} {token}")])
        assert response.status_code == 200, scheme
        assert response.json()["kind"] == "user"


async def test_every_401_is_byte_identical(db_url: str) -> None:
    clock = Clock()
    harness = build(db_url, now=clock)
    expired = harness.user_token()
    clock.advance(HOUR + timedelta(seconds=1))
    responses = [
        await harness.get(),
        await harness.get(headers=[("Authorization", "Basic abc")]),
        await harness.get("never-issued-token"),
        await harness.get(expired),
        await harness.get("x" * 5000),
    ]
    assert len({repr(raw(response)) for response in responses}) == 1
    assert_refused(responses[0], 401, UNAUTHORIZED_BODY)


async def test_expired_token_is_401(db_url: str) -> None:
    clock = Clock()
    harness = build(db_url, now=clock)
    token = harness.fake.issue("user", "alice", timedelta(seconds=30))
    assert (await harness.get(token)).status_code == 200
    clock.advance(timedelta(seconds=30))
    assert_refused(await harness.get(token), 401, UNAUTHORIZED_BODY)


async def test_without_an_authenticator_every_run_is_401(db_url: str) -> None:
    harness = build(db_url)
    token = harness.user_token()
    harness.configure(authenticator=None)
    assert_refused(await harness.get(token), 401, UNAUTHORIZED_BODY)
    assert harness.seen == []


# --- criterion 2: unattended runs ---------------------------------------------------------------


async def test_service_run_has_the_identity_principals_and_enabled_sources(
    db_url: str, aconn: AConn
) -> None:
    a, b = await new_source(aconn), await new_source(aconn)
    off = await new_source(aconn, enabled=False)
    other = await new_source(aconn)  # enabled, not in the identity's scope
    await new_service(aconn, "indexer", [a, b, off])
    harness = build(db_url)
    response = await harness.get(harness.service_token("indexer"))
    assert response.status_code == 200
    assert response.json() == {
        "kind": "service",
        "principals": sorted([TEAM_B, "service:name/indexer"]),
        "sources": sorted([str(a), str(b)]),
        "warnings": [],
    }
    assert other not in harness.seen[0].scope.sources
    assert harness.mapping.calls == 0  # a service run never asks the directory


@pytest.mark.parametrize("variant", ["indexe", "indexer2", "index-er", "xindexer"])
async def test_unknown_disabled_and_near_miss_service_names_are_one_403(
    db_url: str, aconn: AConn, variant: str
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    await new_service(aconn, "paused", [source], enabled=False)
    harness = build(db_url)
    unknown = await harness.get(harness.service_token(variant))
    disabled = await harness.get(harness.service_token("paused"))
    never = await harness.get(harness.service_token("svc-" + uuid4().hex[:8]))
    assert_refused(unknown, 403, FORBIDDEN_BODY)
    assert raw(unknown) == raw(disabled) == raw(never)
    assert harness.seen == []
    assert (await harness.get(harness.service_token("indexer"))).status_code == 200


# --- criterion 3: user-initiated runs -----------------------------------------------------------


async def test_user_run_without_header_gets_every_enabled_source(db_url: str, aconn: AConn) -> None:
    a, b = await new_source(aconn), await new_source(aconn)
    off = await new_source(aconn, enabled=False)
    harness = build(db_url)
    response = await harness.get(harness.user_token())
    assert response.json() == {
        "kind": "user",
        "principals": ALICE,
        "sources": sorted([str(a), str(b)]),
        "warnings": [],
    }
    assert off not in harness.seen[0].scope.sources


async def test_user_run_scope_is_narrowed_to_the_entitlement(db_url: str, aconn: AConn) -> None:
    a, b = await new_source(aconn), await new_source(aconn)
    off = await new_source(aconn, enabled=False)
    harness = build(db_url)
    token = harness.user_token()
    only_a = await harness.get(token, sources=str(a))
    assert only_a.json()["sources"] == [str(a)]
    assert only_a.json()["warnings"] == []
    with_dropped = await harness.get(token, sources=ids(a, off, uuid4()))
    assert with_dropped.json()["sources"] == [str(a)]
    assert with_dropped.json()["warnings"] == ["scope_incomplete"]
    spaced = await harness.get(token, sources=f" {a} ,\t{b}")
    assert spaced.json()["sources"] == sorted([str(a), str(b)])


async def test_service_header_can_only_narrow(db_url: str, aconn: AConn) -> None:
    a, b = await new_source(aconn), await new_source(aconn)
    outside = await new_source(aconn)
    await new_service(aconn, "indexer", [a, b])
    harness = build(db_url)
    token = harness.service_token("indexer")
    response = await harness.get(token, sources=ids(a, outside))
    assert response.json()["sources"] == [str(a)]
    assert response.json()["warnings"] == ["scope_incomplete"]


# --- criterion 4: the mapping provider fails ----------------------------------------------------


@pytest.mark.parametrize("mode", ["fail", "time_out", "stall"])
async def test_mapping_unavailable_is_503_and_no_run(db_url: str, aconn: AConn, mode: str) -> None:
    await new_source(aconn)
    harness = build(db_url)
    harness.configure(mapping_timeout=0.2)
    getattr(harness.mapping, mode)()
    response = await harness.get(harness.user_token())
    assert_refused(response, 503, UNAVAILABLE_BODY)
    assert harness.seen == []


async def test_mapping_with_public_or_platform_principal_is_503_not_partial(
    db_url: str, aconn: AConn
) -> None:
    await new_source(aconn)

    class Partial:
        def __init__(self, extra: str) -> None:
            self.extra = extra

        async def principals_for(self, identity: object) -> frozenset[Any]:
            return frozenset({parse_principal(TEAM_A), parse_principal(self.extra)})

    for extra in ("public", "service:name/indexer", "user:id/bob"):
        harness = build(db_url, mapping_provider=Partial(extra))
        response = await harness.get(harness.user_token())
        assert_refused(response, 503, UNAVAILABLE_BODY)
        assert harness.seen == []


async def test_no_mapping_provider_is_503(db_url: str, aconn: AConn) -> None:
    await new_source(aconn)
    harness = build(db_url)
    harness.configure(mapping_provider=None)
    assert_refused(await harness.get(harness.user_token()), 503, UNAVAILABLE_BODY)
    assert harness.seen == []


# --- criterion 5: identity only from the authenticated caller -----------------------------------

SPOOF_HEADERS = {
    "X-Brain-Identity": "service:name/indexer",
    "X-Brain-Service": "indexer",
    "X-Brain-User": "bob",
    "X-Forwarded-User": "bob",
    "X-Remote-User": "indexer",
    "Cookie": "session=indexer",
}


async def test_user_token_with_spoofing_headers_gets_the_user_scope(
    db_url: str, aconn: AConn
) -> None:
    mine = await new_source(aconn)
    await new_service(aconn, "indexer", [mine], principals=(TEAM_B,))
    harness = build(db_url)
    token = harness.user_token()
    plain = await harness.get(token)
    spoofed = await harness.get(token, headers=SPOOF_HEADERS, params={"identity": "indexer"})
    assert spoofed.json() == plain.json()
    assert spoofed.json()["kind"] == "user"
    assert spoofed.json()["principals"] == ALICE
    assert harness.seen[-1].subject == Subject("user", "alice", [parse_principal(TEAM_A)])


async def test_service_token_with_user_headers_stays_the_service(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    harness = build(db_url)
    response = await harness.get(
        harness.service_token("indexer"), headers={"X-Brain-Identity": "user:id/alice"}
    )
    assert response.json()["kind"] == "service"
    assert harness.mapping.calls == 0


async def test_spoofing_headers_without_a_token_are_401(db_url: str) -> None:
    harness = build(db_url)
    response = await harness.get(headers=SPOOF_HEADERS, params={"access_token": "x"})
    assert_refused(response, 401, UNAUTHORIZED_BODY)
    assert harness.authenticator.calls == 0


# --- criterion 6: the X-Brain-Sources header ----------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "not-a-uuid",
        ",",
        "{0}, ",
        "{0},,{0}",
        "{{{0}}}",
        "urn:uuid:{0}",
        "{1}",  # hex without hyphens
        "{0}x",
        "{0};{0}",
        "{0}\u00a0",
    ],
)
async def test_malformed_sources_header_is_400(db_url: str, aconn: AConn, value: str) -> None:
    source = await new_source(aconn)
    harness = build(db_url)
    token = harness.user_token()
    header = value.format(source, source.hex)
    transport = httpx.ASGITransport(app=harness.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/_test/run",
            headers=[
                (b"X-Request-ID", REQUEST_ID.encode()),
                (b"Authorization", f"Bearer {token}".encode()),
                (b"X-Brain-Sources", header.encode("latin-1")),
            ],
        )
    assert_refused(response, 400, INVALID_SOURCES_BODY)
    assert harness.seen == []
    assert harness.mapping.calls == 0  # refused before the directory or the database


async def test_more_than_100_sources_is_400_and_100_is_fine(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    harness = build(db_url)
    token = harness.user_token()
    hundred = [source] + [uuid4() for _ in range(99)]
    ok = await harness.get(token, sources=ids(*hundred))
    assert ok.json()["sources"] == [str(source)]
    over = await harness.get(token, sources=ids(*hundred, uuid4()))
    assert_refused(over, 400, INVALID_SOURCES_BODY)
    repeated = await harness.get(token, sources=ids(*([source] * 101)))
    assert_refused(repeated, 400, INVALID_SOURCES_BODY)


@pytest.mark.parametrize("value", ["", " ", "\t "])
async def test_empty_sources_header_is_an_empty_scope(
    db_url: str, aconn: AConn, value: str
) -> None:
    await new_source(aconn)
    harness = build(db_url)
    response = await harness.get(harness.user_token(), sources=value)
    assert response.status_code == 200
    assert response.json()["sources"] == []
    assert harness.seen[0].scope.sources == frozenset()


async def test_two_sources_headers_are_400(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    harness = build(db_url)
    response = await harness.get(
        harness.user_token(),
        headers=[("X-Brain-Sources", str(source)), ("X-Brain-Sources", str(source))],
    )
    assert_refused(response, 400, INVALID_SOURCES_BODY)


async def test_bad_sources_with_bad_credentials_is_401(db_url: str) -> None:
    harness = build(db_url)
    response = await harness.get("never-issued", sources="not-a-uuid")
    assert_refused(response, 401, UNAUTHORIZED_BODY)


# --- criterion 7: the routes of create_app that run as a caller -----------------------------------


def test_create_app_has_no_route_that_runs_as_a_caller_but_the_read_routes() -> None:
    app = create_app(Settings(), {})
    paths = {getattr(route, "path", None) for route in app.routes}
    assert paths == {"/healthz", "/readyz", "/related/{asset_id}", "/search", "/read/{asset_id}"}
    for route in app.routes:
        dependant = getattr(route, "dependant", None)
        calls = [] if dependant is None else [dep.call for dep in dependant.dependencies]
        assert run_context not in calls
        # Only the read routes (M10-5: related, M10-3: search, M10-4: read) read as a caller
        # through read_in_run.
        endpoint = getattr(route, "endpoint", None)
        names = getattr(getattr(endpoint, "__code__", None), "co_names", ())
        reads = ("/related/{asset_id}", "/search", "/read/{asset_id}")
        assert ("read_in_run" in names) == (getattr(route, "path", None) in reads)
    assert "read_in_run" not in inspect.getsource(app_module)


# --- criterion 8: attack cases ------------------------------------------------------------------


async def test_disabled_and_never_existing_source_answer_identically(
    db_url: str, aconn: AConn
) -> None:
    await new_source(aconn)
    disabled = await new_source(aconn, enabled=False)
    deleted = await new_source(aconn)
    await aconn.execute("DELETE FROM sources WHERE id = %s", (deleted,))
    harness = build(db_url)
    token = harness.user_token()
    answers = [
        await harness.get(token, sources=str(disabled)),
        await harness.get(token, sources=str(uuid4())),
        await harness.get(token, sources=str(deleted)),
    ]
    assert len({repr(raw(answer)) for answer in answers}) == 1
    assert answers[0].json()["sources"] == []
    assert answers[0].json()["warnings"] == ["scope_incomplete"]
    assert harness.seen[0] == harness.seen[1] == harness.seen[2]


async def test_outside_the_service_scope_answers_like_never_existing(
    db_url: str, aconn: AConn
) -> None:
    mine = await new_source(aconn)
    outside = await new_source(aconn)
    disabled = await new_source(aconn)
    await new_service(aconn, "indexer", [mine, disabled])
    await set_enabled(aconn, disabled, False)
    harness = build(db_url)
    token = harness.service_token("indexer")
    answers = [
        await harness.get(token, sources=str(outside)),
        await harness.get(token, sources=str(disabled)),
        await harness.get(token, sources=str(uuid4())),
    ]
    assert len({repr(raw(answer)) for answer in answers}) == 1
    assert harness.seen[0] == harness.seen[1] == harness.seen[2]


@pytest.mark.parametrize("header", [None, "", "{0}", "{0},{1}"])
async def test_empty_mapping_gives_an_empty_scope(
    db_url: str, aconn: AConn, header: str | None
) -> None:
    a, b = await new_source(aconn), await new_source(aconn)
    empty = FakeMappingProvider()
    harness = build(db_url, mapping=empty)
    sources = None if header is None else header.format(a, b)
    response = await harness.get(harness.user_token("nobody"), sources=sources)
    assert response.status_code == 200
    body = response.json()
    assert body["sources"] == []
    assert body["principals"] == []  # never public-only, never all sources
    assert "public" not in body["principals"]
    assert empty.calls == 1
    ctx = harness.seen[0]
    assert ctx.scope.sources == frozenset()
    assert not any(principal.is_public for principal in ctx.scope.principals)


async def test_no_enabled_source_in_the_catalog_gives_an_empty_scope() -> None:
    with temporary_database(services.database_url()) as url:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            off = await new_source(conn, enabled=False)
            await new_service(conn, "indexer", [off])
        harness = build(url)
        user = await harness.get(harness.user_token())
        assert user.json()["sources"] == []
        assert user.json()["principals"] == ALICE
        asked = await harness.get(harness.user_token(), sources=str(off))
        assert asked.json()["sources"] == []
        service = await harness.get(harness.service_token("indexer"))
        assert service.json()["sources"] == []


async def test_source_disabled_before_the_request_is_not_in_scope(
    db_url: str, aconn: AConn
) -> None:
    a, b = await new_source(aconn), await new_source(aconn)
    await new_service(aconn, "indexer", [a, b])
    harness = build(db_url)
    user, service = harness.user_token(), harness.service_token("indexer")
    assert set((await harness.get(user)).json()["sources"]) == {str(a), str(b)}
    await set_enabled(aconn, b, False)
    assert (await harness.get(user)).json()["sources"] == [str(a)]
    assert (await harness.get(service)).json()["sources"] == [str(a)]
    narrowed = await harness.get(user, sources=ids(a, b))
    assert narrowed.json() == {
        "kind": "user",
        "principals": ALICE,
        "sources": [str(a)],
        "warnings": ["scope_incomplete"],
    }
