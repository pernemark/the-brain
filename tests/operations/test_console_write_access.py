"""Who may write through the console, the paths, the body, and what a failure leaves (M13-6
criteria 1, 2, 3 and 14). Real PostgreSQL. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi import HTTPException
from psycopg_pool import AsyncConnectionPool

from brain.core import source_secrets
from brain.operations import onboard
from brain.operations.app import create_operator_app
from brain.operations.console_body_policy import MAX_BYTES, MAX_CREDENTIAL_BYTES
from brain.operations.write_transaction import TransactionUnavailable, write_transaction
from tests.operations.console_support import LIST, NOT_FOUND_BODY, UNKNOWN, ActiveConnections
from tests.operations.console_write_support import ENTERED, Bench, seen
from tests.operations.support import (
    FORBIDDEN_BODY,
    OPERATOR,
    REQUEST_ID,
    UNAVAILABLE_BODY,
    AConn,
    operator,
    settings,
)

pytestmark = pytest.mark.anyio
CHANGE: dict[str, Any] = {
    "expected_digest": "x",
    "schedule": None,
    "reconcile_schedule": None,
    "settings": {},
}
NEW: dict[str, Any] = {
    "name": "n",
    "connector_type": "t",
    "schedule": None,
    "reconcile_schedule": None,
}
# method, path below the source, a body of the right form
REQUESTS: tuple[tuple[str, str, Any], ...] = (
    ("PUT", "", CHANGE),
    ("PUT", "/credentials/token", {"expected_digest": "x", "value": "x"}),
    ("POST", "/approve", {"expected_digest": "x", "references": ["x"]}),
    ("POST", "/test", {"expected_digest": "x"}),
    ("POST", "/enable", {"expected_digest": "x"}),
    ("POST", "/disable", {}),
    ("POST", "/sync", {}),
    ("DELETE", "", None),
)
OVERSIZED = b"x" * (MAX_CREDENTIAL_BYTES + 1)


async def call(
    app: Any, method: str, path: str, authorization: list[str], chunks: list[bytes], *,
    length: str | None = None, endless: bool = False,
) -> tuple[tuple[int, list[tuple[str, str]], bytes], int]:  # fmt: skip
    """The raw answer and how many parts of the body the app asked for."""
    asked = 0
    headers = [(b"x-request-id", REQUEST_ID.encode())]
    headers += [(b"authorization", each.encode()) for each in authorization]
    if length is not None:
        headers.append((b"content-length", length.encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": unquote(path),
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": headers,
        "server": ("test", 80),
        "client": ("127.0.0.1", 1),
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal asked
        asked += 1
        if asked <= len(chunks):
            more = endless or asked < len(chunks)
            return {"type": "http.request", "body": chunks[asked - 1], "more_body": more}
        await asyncio.Event().wait()  # nothing more, and no disconnect
        raise AssertionError

    async def send(message: Any) -> None:
        sent.append(message)

    async with asyncio.timeout(20):
        await app(scope, receive, send)
    start = sent[0]
    body = b"".join(each.get("body", b"") for each in sent[1:])
    shown = sorted((k.decode(), v.decode()) for k, v in start["headers"])
    return (start["status"], shown, body), asked


# --- criterion 1: access --------------------------------------------------------------------------


async def test_a_refused_caller_gets_the_answer_of_metrics_whatever_it_sends(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = await bench.ready("wiki")
    for name in ("unlisted", "disabled-ops"):
        await operator(bench.conn, name, enabled=name == "unlisted")
    listed = [OPERATOR, "disabled-ops", "missing-ops"]
    console = bench.rebuilt(operator_identities=listed).console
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

    def refuse(*_: Any) -> None:
        raise AssertionError("a refused caller reached the directory")

    for name in ("held", "store", "delete_all"):
        monkeypatch.setattr(source_secrets, name, refuse)
    before, calls = await bench.everything(), len(bench.connector.sources)
    paths: list[tuple[str, str, Any]] = [("POST", LIST, {**NEW, "settings": {}})]
    for method, rest, body in REQUESTS:
        paths += [(method, f"{LIST}/{text}{rest}", body) for text in (known["id"], UNKNOWN, "x")]
    for caller, (sent, status, borrowed) in callers.items():
        reference, _ = await call(console.app, "GET", "/metrics", sent, [])
        assert reference[0] == status, caller
        for method, path, body in paths:
            valid = json.dumps(body).encode()
            for given in (valid, b"{", OVERSIZED) if path.endswith(known["id"]) else (valid,):
                count = console.connections.borrows
                answer, asked = await call(console.app, method, path, sent, [given])
                assert answer == reference, (caller, method, path)
                assert console.connections.borrows - count == borrowed, (caller, method, path)
                if not borrowed:
                    assert asked == 0, (caller, method, path)
    assert await bench.everything() == before
    assert len(bench.connector.sources) == calls


# --- criterion 2: the paths -----------------------------------------------------------------------


async def test_without_types_there_is_no_write_and_an_unknown_method_stays_405() -> None:
    plain = create_operator_app(settings())
    full = create_operator_app(settings(), connector_types=["web"])
    for method in ("POST", "PUT", "DELETE"):
        for path in (LIST, f"{LIST}/{UNKNOWN}"):
            assert (await call(plain, method, path, [], []))[0][0] == 404
    for method, path in (
        ("PATCH", LIST),
        ("PUT", LIST),
        ("DELETE", LIST),
        ("PATCH", f"{LIST}/{UNKNOWN}"),
        ("HEAD", f"{LIST}/{UNKNOWN}"),
    ):
        assert (await call(full, method, path, [], []))[0][0] == 405


async def test_every_other_path_is_the_fixed_404(bench: Bench) -> None:
    source = await bench.ready("wiki")
    known, app = source["id"], bench.console.app
    bearer = [f"Bearer {bench.console.token()}"]
    before = await bench.everything()
    wrong = [
        ("POST", ""),
        ("POST", known),
        *(("POST", f"{known}/{rest}") for rest in ("", "enable/", "/enable", "other", "Enable")),
        *(("POST", f"{known}/{rest}") for rest in ("enable%0A", "credentials/token", "edit")),
        ("POST", f"{known.upper()}/enable"),
        ("POST", f"{known.replace('-', '')}/enable"),
        ("PUT", ""),
        ("PUT", f"{known}/"),
        ("PUT", f"{known}%0A"),
        ("PUT", f"{known}/enable"),
        ("PUT", f"{known}/credentials"),
        *(
            ("PUT", f"{known}/credentials/{field}")
            for field in ("", "Bad", "1a", "a-b", "a" * 65, "token/", "token%0A", "..", "a%00")
        ),
        ("DELETE", ""),
        ("DELETE", f"{known}/"),
        ("DELETE", f"%20{known}"),
        ("DELETE", f"{known}/credentials/token"),
    ]
    for method, rest in wrong:
        for path in {f"{LIST}/{rest}", f"{LIST}/{rest.replace('/', '%2F')}"}:
            (status, headers, body), asked = await call(app, method, path, bearer, [b"{}"])
            assert (status, body) == (404, NOT_FOUND_BODY), (method, path)
            assert asked == 0
            assert "location" not in dict(headers)
    assert await bench.everything() == before
    # The control: an encoded slash is a slash, so this path is one of the contract.
    sent = json.dumps(seen(source)).encode()
    good, _ = await call(app, "POST", f"{LIST}/{known}%2Fenable", bearer, [sent])
    assert good[0] == 200


# --- criterion 3: the body ------------------------------------------------------------------------


async def test_the_limits_count_the_bytes_and_not_the_header(bench: Bench) -> None:
    source = await bench.add("wiki", ENTERED)
    bearer = [f"Bearer {bench.console.token()}"]
    new: tuple[str, str | None, Any] = ("POST", None, {**NEW, "settings": {}})
    for method, rest, form in (*REQUESTS[:-1], new):
        path = LIST if rest is None else f"{LIST}/{source['id']}{rest}"
        limit = MAX_CREDENTIAL_BYTES if rest == "/credentials/token" else MAX_BYTES
        body = json.dumps(form).encode()
        full = body + b" " * (limit - len(body))
        for data, over in ((full, False), (full + b" ", True)):
            for chunks, length in (
                ([data], None),
                ([data], "2"),
                ([data[:7], data[7:-1], data[-1:]], str(len(data) * 9)),
            ):
                (status, _, answer), _ = await call(
                    bench.console.app, method, path, bearer, chunks, length=length
                )
                if over:
                    error = json.loads(answer)["error"]
                    assert (status, error["code"], error["field"]) == (413, "too_large", None)
                else:
                    assert status != 413, (method, path)


async def test_a_body_that_never_ends_is_a_503_in_time(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    app = bench.rebuilt(operator_timeout_seconds=1).console.app
    bearer = [f"Bearer {bench.console.token()}"]
    sent = [
        call(app, method, f"{LIST}/{source['id']}{rest}", bearer, [b"{"], endless=True)
        for method, rest, _ in REQUESTS[:-1]
    ]
    sent.append(call(app, "POST", LIST, bearer, [b"{"], endless=True))
    for (status, _, body), _ in await asyncio.gather(*sent):
        assert (status, body) == (503, UNAVAILABLE_BODY)


async def test_the_body_is_refused_before_the_source_and_after_the_check(bench: Bench) -> None:
    gone = await bench.add("gone", {})
    await bench.ok("DELETE", f"/{gone['id']}")
    for text in (UNKNOWN, gone["id"]):
        for method, rest, _ in REQUESTS[:-1]:
            found = await bench.refused(method, f"/{text}{rest}", content=b'{"canary-key": 1}')
            assert found == (422, "invalid", None)
    # A removal has no body, and one that is sent is not read.
    bearer = [f"Bearer {bench.console.token()}"]
    path = f"{LIST}/{gone['id']}"
    answer, asked = await call(bench.console.app, "DELETE", path, bearer, [b"{"], endless=True)
    assert (answer[0], asked) == (200, 0)


async def test_an_infinite_number_is_refused_with_its_field(bench: Bench) -> None:
    body = json.dumps({**bench.definition(), "settings": {"n": 7}}).replace("7", "1e999").encode()
    assert await bench.refused("POST", "", content=body) == (422, "invalid", "settings")


# --- criterion 14: failures -----------------------------------------------------------------------


class Failing:
    """Before the statement that holds ``text``, or after it, ``instead`` is run."""

    def __init__(self, inner: AConn, text: str, instead: str) -> None:
        self._inner, self._text, self._instead = inner, text, instead

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if self._text in str(query):
            await self._inner.execute(self._instead)
        return await self._inner.execute(query, params)


async def write_all(bench: Bench) -> list[tuple[str, str, Any]]:
    """Every write of an approved source, with a body that is accepted."""
    source = await bench.ready("wiki", {**ENTERED, "url": "a"})
    digest = {"expected_digest": source["settings_digest"]}
    path = f"/{source['id']}"
    return [
        ("PUT", path, bench.edit(source, {**ENTERED, "url": "b"})),
        ("PUT", f"{path}/credentials/token", {**digest, "value": "new"}),
        ("POST", f"{path}/approve", {**digest, "references": ["console:token"]}),
        ("POST", f"{path}/enable", digest),
        ("DELETE", path, None),
        ("POST", "", bench.definition("other", ENTERED)),
    ]


@pytest.mark.parametrize("instead", ["SELECT 1/0", "SELECT pg_sleep(5)"])
@pytest.mark.parametrize("text", ["current_setting", "FOR NO KEY UPDATE", "advisory"])
async def test_a_failed_statement_leaves_nothing(bench: Bench, text: str, instead: str) -> None:
    writes = await write_all(bench)
    connections = ActiveConnections(bench.url, wrap=lambda conn: Failing(conn, text, instead))
    broken = bench.rebuilt(connections=connections, operator_timeout_seconds=1)
    before = await bench.everything()
    for method, path, body in writes:
        if (text == "advisory") != (path == "") and text != "current_setting":
            continue
        response = await broken.send(method, path, body)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY), (method, path)
        assert response.headers["cache-control"] == "no-store"
    assert await bench.everything() == before
    assert len(bench.files()) == 1
    assert connections.active == 0


async def test_a_wait_for_a_lock_is_bounded(bench: Bench) -> None:
    writes = await write_all(bench)
    short = bench.rebuilt(operator_timeout_seconds=1)
    before = await bench.everything()
    other = await bench.connection()
    async with other, other.transaction():
        await other.execute("SELECT 1 FROM sources FOR UPDATE")
        for method, path, body in writes[:-1]:
            response = await short.send(method, path, body)
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert await bench.everything() == before


async def test_a_fault_at_the_commit_leaves_nothing(bench: Bench) -> None:
    writes = await write_all(bench)
    await bench.rows(
        "CREATE FUNCTION fail() RETURNS trigger LANGUAGE plpgsql AS "
        "$$BEGIN RAISE EXCEPTION 'canary-commit'; END$$"
    )
    for table in ("sources", "source_secret_bindings"):
        await bench.rows(
            f"CREATE CONSTRAINT TRIGGER fail_{table} AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail()"
        )
    before = await bench.everything()
    for method, path, body in writes:
        if path.endswith("/credentials/token"):
            continue  # it changes no row
        response = await bench.send(method, path, body)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY), (method, path)
    assert await bench.everything() == before
    assert len(bench.files()) == 1


async def test_a_busy_connection_and_a_closed_pool_are_the_fixed_503(bench: Bench) -> None:
    writes = await write_all(bench)
    busy = await bench.connection()
    await busy.execute("BEGIN")

    @asynccontextmanager
    async def given() -> AsyncIterator[AConn]:
        yield busy

    for connections in (given, AsyncConnectionPool(bench.url, open=False).connection):
        broken = bench.rebuilt(connections=connections)
        for method, path, body in writes:
            response = await broken.send(method, path, body)
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    await busy.close()


async def test_a_transaction_states_and_checks_what_it_is(bench: Bench) -> None:
    async with await bench.connection() as conn:
        await conn.execute("SET default_transaction_isolation = 'serializable'")
        await conn.execute("SET default_transaction_read_only = on")
        async with write_transaction(conn, timeout_seconds=7):
            for name, value in (
                ("transaction_isolation", "read committed"),
                ("transaction_read_only", "off"),
                ("statement_timeout", "7s"),
            ):
                cursor = await conn.execute("SELECT current_setting(%s)", (name,))
                assert await cursor.fetchone() == (value,)
        for bad in (0, 121, True, 1.5):
            with pytest.raises(TransactionUnavailable):
                async with write_transaction(conn, timeout_seconds=bad):  # type: ignore[arg-type]
                    pass
        async with conn.transaction():
            with pytest.raises(TransactionUnavailable, match="not idle"):
                async with write_transaction(conn, timeout_seconds=7):
                    pass


async def test_an_exception_of_the_framework_in_a_write_is_a_503(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki")

    async def broken(*_: Any) -> None:
        raise HTTPException(418, "canary")

    monkeypatch.setattr(onboard, "enable", broken)
    response = await bench.send("POST", f"/{source['id']}/enable", seen(source))
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)


async def test_a_request_authenticates_once_and_every_transaction_confirms(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", ENTERED)
    fake = bench.console.fake
    asked: list[int] = []
    real = fake.authenticate

    async def counted(*args: Any) -> Any:
        asked.append(1)
        return await real(*args)

    monkeypatch.setattr(fake, "authenticate", counted)
    await bench.store(source)
    assert len(asked) == 1
    # Disabled between the two transactions of one request: the second one refuses.
    seen: list[int] = []

    @asynccontextmanager
    async def connections() -> AsyncIterator[AConn]:
        seen.append(1)
        if len(seen) == 2:
            await operator(bench.conn, enabled=False)
        async with ActiveConnections(bench.url)() as conn:
            yield conn

    body = {"expected_digest": source["settings_digest"], "value": "new"}
    path = f"/{source['id']}/credentials/token"
    response = await bench.rebuilt(connections=connections).send("PUT", path, body)
    assert (response.status_code, response.content) == (403, FORBIDDEN_BODY)
    assert bench.file(source).read_text() != "new"
