"""Who gets the console's read routes, and what everybody else gets (M13-5 criteria 1, 2, 12).
Real PostgreSQL, synthetic data."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute
from psycopg_pool import AsyncConnectionPool

from brain.api.app import create_app
from brain.core.catalog.source_removal import remove
from brain.core.operator_token import OperatorTokenAuthenticator
from brain.operations.app import create_operator_app
from brain.operations.console_routes import InvalidConnectorTypes
from tests.operations.console_support import (
    LIST,
    NOT_FOUND_BODY,
    UNKNOWN,
    ActiveConnections,
    Before,
    Console,
    add,
    approve,
    build_console,
)
from tests.operations.fact_support import ROUTES
from tests.operations.support import (
    OPERATOR,
    REQUEST_ID,
    UNAVAILABLE_BODY,
    AConn,
    fetch,
    operator,
    raw,
    settings,
)

pytestmark = pytest.mark.anyio

ID_TEXTS = (UNKNOWN, "not-an-id", "", f"{UNKNOWN}/", "a%2Fb", f"{UNKNOWN}%0A", "a%0Ab")


async def ask(console: Console, path: str, authorization: list[str]) -> httpx.Response:
    headers = [("X-Request-ID", REQUEST_ID)]
    return await fetch(console.app, path, headers + [("Authorization", a) for a in authorization])


# --- criterion 1: access --------------------------------------------------------------------------


async def test_a_refused_caller_gets_the_answer_of_metrics_whatever_the_path(
    db_url: str, aconn: AConn
) -> None:
    known = await add(aconn, "synthetic-known")
    for name in (OPERATOR, "unlisted"):
        await operator(aconn, name)
    await operator(aconn, "disabled-ops", enabled=False)
    listed = [OPERATOR, "disabled-ops", "missing-ops"]
    console = build_console(db_url, operator_identities=listed)
    good = f"Bearer {console.token()}"
    expired = console.fake.issue("service", OPERATOR, timedelta(microseconds=1))
    await asyncio.sleep(0.01)
    callers: dict[str, tuple[list[str], int, int]] = {  # headers, status, connections borrowed
        "no header": ([], 401, 0),
        "two headers": ([good, good], 401, 0),
        "malformed": (["Basic x"], 401, 0),
        "wrong token": (["Bearer not-a-known-token"], 401, 0),
        "expired token": ([f"Bearer {expired}"], 401, 0),
        "a user named as an operator": ([f"Bearer {console.token('user')}"], 403, 0),
        "unlisted": ([f"Bearer {console.token(name='unlisted')}"], 403, 0),
        "disabled": ([f"Bearer {console.token(name='disabled-ops')}"], 403, 1),
        "unknown": ([f"Bearer {console.token(name='missing-ops')}"], 403, 1),
    }
    for caller, (sent, status, borrowed) in callers.items():
        reference = raw(await ask(console, "/metrics", sent))
        assert reference[0] == status, caller
        for path in (LIST, f"{LIST}/{known}", *(f"{LIST}/{text}" for text in ID_TEXTS)):
            before = console.connections.borrows
            assert raw(await ask(console, path, sent)) == reference, (caller, path)
            assert console.connections.borrows - before == borrowed, (caller, path)
    assert (await ask(console, LIST, [good])).status_code == 200  # the control
    assert (await ask(console, f"{LIST}/{known}", [good])).status_code == 200


async def test_without_an_authenticator_both_routes_are_401(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    connections = ActiveConnections(db_url)
    app = create_operator_app(settings(), connections=connections, connector_types=["web"])
    sent = [("X-Request-ID", REQUEST_ID), ("Authorization", f"Bearer {'a' * 40}")]
    reference = raw(await fetch(app, "/metrics", sent))
    assert reference[0] == 401
    for path in (LIST, f"{LIST}/{UNKNOWN}"):
        assert raw(await fetch(app, path, sent)) == reference
    assert connections.borrows == 0


async def test_the_operator_token_file_lets_the_operator_in(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    await operator(aconn, "operator")
    token = secrets.token_hex(24)
    (tmp_path / "operator_token").write_text(token)
    changes: dict[str, Any] = {"secrets_dir": tmp_path, "operator_identities": ["operator"]}
    console = build_console(
        db_url, authenticator=OperatorTokenAuthenticator(settings(**changes)), **changes
    )
    assert (await console.get(LIST, token)).status_code == 200
    assert (await console.get(f"{LIST}/{UNKNOWN}", token)).status_code == 404
    assert (await console.get(LIST, secrets.token_hex(24))).status_code == 401


async def test_a_disable_or_a_change_is_seen_by_the_next_request(db_url: str, aconn: AConn) -> None:
    """Criterion 13, last part: nothing is kept between requests."""
    await operator(aconn)
    source_id = await add(aconn, "synthetic-before")
    console = build_console(db_url, operator_metrics_cache_seconds=300)
    token = console.token()
    assert set(await console.named()) == {"synthetic-before"}
    await aconn.execute("UPDATE sources SET name = 'synthetic-after'")
    assert set(await console.named()) == {"synthetic-after"}
    assert (await console.detail(source_id))["source"]["name"] == "synthetic-after"
    await operator(aconn, enabled=False)
    for path in (LIST, f"{LIST}/{source_id}"):
        response = await console.get(path, token)
        assert (response.status_code, response.content) == (403, b'{"detail":"forbidden"}')


# --- criterion 2: the routes ----------------------------------------------------------------------


def routes(app: Any) -> dict[str, set[str] | None]:
    return {r.path: r.methods for r in app.routes if isinstance(r, APIRoute)}


def test_the_routes_are_there_only_when_the_types_are_passed() -> None:
    plain: dict[str, set[str] | None] = {"/metrics": {"GET"}, "/healthz": {"GET"}}
    assert routes(create_operator_app(settings())) == plain
    for types in ([], ["web"]):
        app = create_operator_app(settings(), connector_types=types)
        found = routes(app)
        assert {path: found.pop(path) for path in plain} == plain
        # One route per method: the last one listed is the one a dict of paths keeps.
        page = {"/", "/static/{name:operator_rest}"}  # M13-7
        page |= set(ROUTES.values())  # M13-20: GET alone too
        requests = "/api/requests"  # M13-29
        one = f"{requests}/{{number:operator_rest}}"
        identities = [  # M12-85: for the client's door alone, which its own tests hold
            ("/api/identities", "GET"),
            ("/api/identity", "GET"),
            ("/api/identity/disable", "POST"),
            ("/api/identity/principals", "PUT"),
            ("/api/identity/sources", "PUT"),
        ]
        assert set(found) == {
            *(LIST, f"{LIST}/{{source_id:operator_rest}}", *page),
            *(path for path, _ in identities),
            *(requests, one, f"{one}/withdraw"),
            *(f"{one}/confirm", f"{one}/reject"),  # M13-18
        }
        assert {path: found[path] for path in page} == {path: {"GET"} for path in page}
        served = sorted(
            (route.path, *sorted(route.methods or ()))
            for route in app.routes
            if isinstance(route, APIRoute) and route.path not in {*plain, *page}
        )
        rest = f"{LIST}/{{source_id:operator_rest}}"
        assert served == [
            *identities,
            (requests, "GET"),
            (requests, "POST"),
            (one, "GET"),
            (one, "POST"),
            (f"{one}/confirm", "POST"),
            (f"{one}/reject", "POST"),
            (f"{one}/withdraw", "POST"),
            (LIST, "GET"),
            (LIST, "POST"),
            *((rest, method) for method in ("DELETE", "GET", "POST", "PUT")),
        ]
        assert len(app.routes) == 28


def test_the_caller_facing_app_has_no_console_route() -> None:
    app = create_app(settings(), checks={})
    assert "/healthz" in {getattr(route, "path", "") for route in app.routes}  # the control
    assert not [r for r in app.routes if getattr(r, "path", "").startswith("/api")]


@pytest.mark.parametrize("method", ["PATCH", "HEAD", "OPTIONS"])
async def test_a_method_the_contract_does_not_have_is_not_served(method: str) -> None:
    app = create_operator_app(settings(), connector_types=["web"])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for path in (LIST, f"{LIST}/{UNKNOWN}"):
            assert (await client.request(method, path)).status_code == 405


async def test_no_path_redirects(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic-known")
    console = build_console(db_url)
    for path in (f"{LIST}/", f"{LIST}/{source_id}/", f"{LIST}//", "/metrics/", "/healthz/"):
        response = await console.get(path)
        assert response.status_code == 404, path
        assert "location" not in response.headers
        if path.startswith(LIST):  # after the check, so the contract's own refusal
            assert response.content == NOT_FOUND_BODY


@pytest.mark.parametrize("types", [["Web"], ["web", ""], [" web"], ["web", 3], [None], "web"])
def test_a_bad_connector_type_stops_the_build_with_fixed_text(types: Any) -> None:
    with pytest.raises(InvalidConnectorTypes) as refused:
        create_operator_app(settings(), connector_types=types)
    assert str(refused.value) == "a connector type is not a valid type name"
    assert refused.value.__context__ is None


# --- criterion 12: failures, and one snapshot -----------------------------------------------------


class Failing:
    """The statement that holds ``text`` fails, or outlasts the bound."""

    def __init__(self, inner: AConn, text: str, instead: str) -> None:
        self._inner, self._text, self._instead = inner, text, instead

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if self._text in str(query):
            await self._inner.execute(self._instead)
        return await self._inner.execute(query, params)


READS = ("FROM source_secret_bindings", "CROSS JOIN LATERAL", "id DESC LIMIT")


@pytest.mark.parametrize("instead", ["SELECT 1/0", "SELECT pg_sleep(5)"])
@pytest.mark.parametrize("text", READS)
async def test_a_failing_or_slow_query_is_the_fixed_503(
    db_url: str, aconn: AConn, text: str, instead: str
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic-known")
    connections = ActiveConnections(db_url, wrap=lambda conn: Failing(conn, text, instead))
    console = build_console(db_url, connections=connections, operator_timeout_seconds=1)
    paths = [f"{LIST}/{source_id}"] if text == READS[2] else [LIST, f"{LIST}/{source_id}"]
    for path in paths:
        response = await console.get(path)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert response.headers["cache-control"] == "no-store"
    assert connections.active == 0


async def test_a_refused_snapshot_and_a_closed_pool_are_the_fixed_503(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    await aconn.execute("BEGIN")

    @asynccontextmanager
    async def busy() -> AsyncIterator[AConn]:
        yield aconn

    pool = AsyncConnectionPool(db_url, open=False)
    for connections in (busy, pool.connection):
        console = build_console(db_url, connections=connections)
        for path in (LIST, f"{LIST}/{UNKNOWN}"):
            response = await console.get(path)
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    await aconn.execute("ROLLBACK")


async def test_an_answer_that_cannot_be_built_is_the_fixed_503(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic-known")
    console = build_console(db_url)

    def broken(*_: Any) -> Any:
        raise RuntimeError("canary-build-failure")

    monkeypatch.setattr("brain.operations.console_routes.list_answer", broken)
    monkeypatch.setattr("brain.operations.console_routes.detail_answer", broken)
    for path in (LIST, f"{LIST}/{source_id}"):
        response = await console.get(path)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)


@pytest.mark.parametrize("text", READS)
async def test_a_removal_between_two_reads_does_not_mix_the_answers(
    db_url: str, aconn: AConn, text: str, tmp_path: Path
) -> None:
    await operator(aconn)
    config = {"token_ref": "placed_token"}
    source_id = await add(aconn, "synthetic-known", config=config, schedule="* * * * *")
    await approve(aconn, source_id, "placed_token")

    def racing(action: Callable[[], Any]) -> Console:
        connections = ActiveConnections(db_url, wrap=lambda conn: Before(conn, text, action))
        return build_console(db_url, connections=connections)

    async def removal() -> None:
        await remove(aconn, source_id)

    console = racing(removal)
    found = (await console.detail(source_id))["source"]
    assert (found["state"], found["credential_state"]) == ("on", "ready")
    assert found["next_sync_at"] is not None
    after = (await console.detail(source_id))["source"]
    assert (after["state"], after["credential_state"]) == ("removed", "unapproved")
    if text != READS[2]:
        fresh = await add(aconn, "synthetic-other", config=config, schedule="* * * * *")
        await approve(aconn, fresh, "placed_token")

        async def second() -> None:
            await remove(aconn, fresh)

        found = (await racing(second).named())["synthetic-other"]
        assert (found["state"], found["credential_state"]) == ("on", "ready")
