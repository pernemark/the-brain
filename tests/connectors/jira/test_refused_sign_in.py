"""Every form of a refused sign-in ends the use of the password (M06-23 criteria 1, 3, 4, 7).
Synthetic; the server of criterion 1 is on loopback, behind the real fetch layer."""

from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
import trustme

from brain.connectors.jira import sign_in_policy
from brain.connectors.jira.errors import JiraError
from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    HttpResponse,
    PermissionUnknown,
    Source,
    SourceLimits,
)
from brain.core.connector_errors import FAILED_REASONS, REFUSED_REASONS, FetchFailed
from brain.core.fetch_adapters import Hop
from brain.core.fetch_client import Fetcher
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.core.secret_refs import SecretReader
from brain.testing.fake_fetch import Exchange, FakeResolver, Replayed, ReplayTransport
from tests.core.fetch_servers import Server, serve
from tests.core.fetch_support import entry, settings

from .limit_support import CALLS, COMMENT, ISSUE, PERMISSIONS, Clock, every_read
from .server import connector, factory_connector, source
from .test_password import PASSWORD, SECRETS, USERNAME, password_config, password_source

pytestmark = pytest.mark.anyio

HOST, OTHER = "jira.example.test", "other.example.test"
CANARY = "JIRA-CANARY-300"
THREE = ("discover", "fetch issue", "permissions issue")


def answer(status: str, *headers: str, body: str = "") -> bytes:
    lines = [f"HTTP/1.1 {status}", *headers, f"Content-Length: {len(body)}", "Connection: close"]
    return ("\r\n".join(lines) + "\r\n\r\n" + body).encode()


SIGN_IN_PAGE = f"<html>sign in {CANARY}-body</html>"


def refusals(other: int, plain: int) -> dict[str, bytes]:
    to = "302 Found"
    return {
        "a redirect on the origin": answer(to, f"Location: /jira/{CANARY}-login"),
        "a redirect to another origin": answer(
            to, f"Location: https://{OTHER}:{other}/{CANARY}-login"
        ),
        "a redirect to http": answer(to, f"Location: http://{HOST}:{plain}/{CANARY}-login"),
        "a 401 that cannot be decoded": answer(
            "401 Unauthorized", "Content-Encoding: gzip", body=SIGN_IN_PAGE
        ),
        "a sign-in page": answer("200 OK", "Content-Type: text/html", body=SIGN_IN_PAGE),
        "a 200 of no type": answer("200 OK", body=SIGN_IN_PAGE),
        "headers too large": answer("401 Unauthorized", *[f"X-{n}: v" for n in range(101)]),
    }


NAMES = tuple(refusals(1, 2))


def passwords_in(server: Server) -> int:
    return sum(b"\r\nauthorization: basic " in head.lower() for head in server.requests)


@dataclass
class Site:
    server: Server
    other: Server
    plain: Server
    source: Source

    async def run(self, checked: CheckedConnector, name: str) -> ConnectorError:
        with pytest.raises(ConnectorError) as caught:
            await CALLS[name](checked, self.source)
        return caught.value


@asynccontextmanager
async def site(tmp_path: Path, name: str) -> AsyncIterator[Site]:
    """Three loopback servers, all reachable by the source: the Jira, another origin and a plain
    ``http`` one. The Jira answers every request with ``refusals()[name]``."""
    ca = trustme.CA()
    ca_file = tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(ca_file))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert(HOST, OTHER).configure_cert(context)
    async with serve(tls=context) as other, serve() as plain:
        answers = refusals(other.port, plain.port)[name]
        async with serve(answers, tls=context, close=True) as server:
            sid = uuid4()
            allow = [
                entry(HOST, [server.port, plain.port], ["127.0.0.1/32"], sources=[sid]),
                entry(OTHER, [other.port], ["127.0.0.1/32"], sources=[sid]),
            ]
            configured = settings(allow, fetch_ca_file=ca_file)
            resolver = FakeResolver({HOST: ("127.0.0.1",), OTHER: ("127.0.0.1",)})
            fetcher = Fetcher(
                for_source(configured, sid), resolver, HttpTransport(configured.fetch_ca_file)
            )
            given = Source(
                sid,
                "jira",
                password_config(base=f"https://{HOST}:{server.port}/jira"),
                SecretReader(SECRETS.__getitem__),
                SourceLimits(),
                fetcher,
            )
            yield Site(server, other, plain, given)


@pytest.mark.parametrize("name", NAMES)
async def test_one_request_holds_the_password(
    name: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Criteria 1 and 7. Mutations: a reason taken out of the table; not remembered."""
    caplog.set_level(logging.DEBUG)
    async with site(tmp_path, name) as made:
        checked = factory_connector()
        seen = []
        for call in THREE:
            error = await made.run(checked, call)
            assert (error.__cause__, error.__context__) == (None, None)
            if call in PERMISSIONS:
                assert type(error) is PermissionUnknown
            else:
                assert isinstance(error, JiraError)
                assert error.reason == "sign_in"
            seen.append(f"{error} {error!r} {error.args}")
        assert passwords_in(made.server) == 1
        assert (made.other.requests, made.plain.requests) == ([], [])
        await made.run(factory_connector(), "fetch issue")  # the next job
        assert passwords_in(made.server) == 2
        assert (made.other.requests, made.plain.requests) == ([], [])
    for record in caplog.records:
        seen.append(f"{record.getMessage()} {getattr(record, 'fields', '')}")
    logged = [r for r in caplog.records if r.getMessage() == "jira refused the sign-in"]
    assert [getattr(r, "fields", None) for r in logged] == [{"reason": "sign_in"}] * 2
    text = " ".join(seen)
    for mark in (CANARY, USERNAME, PASSWORD, HOST, OTHER):
        assert mark not in text


# --- the other answers (criterion 3) ------------------------------------------------------------


class First(ReplayTransport):
    """``first`` answers the request with number 0: a fetch failure by its reason, or an
    exchange's status, headers and body."""

    def __init__(self, first: str | tuple[int, tuple[tuple[str, str], ...], bytes]) -> None:
        super().__init__(every_read()[0].exchanges())
        self.first, self.sends = first, 0

    async def send(self, hop: Hop) -> Replayed:
        self.sends += 1
        served = self.exchanges
        if self.sends == 1:
            if isinstance(self.first, str):
                raise FetchFailed(self.first)
            code, headers, body = self.first
            self.exchanges = [Exchange("GET", hop.url.text, code, headers, body), *served]
        try:
            return await super().send(hop)
        finally:
            self.exchanges = served


HTML = (("Content-Type", "text/html"),)
JSON = (("Content-Type", "application/json"),)
NOT_A_REFUSAL: dict[str, str | tuple[int, tuple[tuple[str, str], ...], bytes]] = {
    "dns": "dns",
    "connect": "connect",
    "tls": "tls",
    "timeout": "timeout",
    "protocol": "protocol",
    "over the bound": (200, (("Content-Length", str(64 * 1024 * 1024)), *JSON), b"{}"),
    "a 500 with HTML": (500, HTML, b"<html></html>"),
    "a 503 with HTML": (503, HTML, b"<html></html>"),
    "a 200 that is no JSON": (200, JSON, b"<html></html>"),
    "a 302 without a target": (302, HTML, b""),
}


@pytest.mark.parametrize("case", NOT_A_REFUSAL)
async def test_after_a_fault_the_next_item_is_read(case: str) -> None:
    """Mutation: ``timeout`` in the table."""
    transport = First(NOT_A_REFUSAL[case])
    checked = connector(every_read()[1], Clock())
    given = password_source(transport)
    with pytest.raises(ConnectorError):
        await checked.fetch(given, ISSUE)
    assert transport.sends == 1
    await checked.fetch(given, COMMENT)
    assert transport.sends > 1


# --- a token (criterion 4) ----------------------------------------------------------------------


REDIRECT = (302, (("Location", f"https://{HOST}/jira/login"),), b"")
REFUSED_ANSWERS: dict[str, tuple[int, tuple[tuple[str, str], ...], bytes]] = {
    "a redirect": REDIRECT,
    "a 401 that cannot be decoded": (401, (("Content-Encoding", "gzip"), *HTML), b"hello"),
    "a sign-in page": (200, HTML, b"<html></html>"),
}


class Always(ReplayTransport):
    """Answers every request, whatever its URL, with one status, header list and body."""

    def __init__(self, given: tuple[int, tuple[tuple[str, str], ...], bytes]) -> None:
        super().__init__(every_read()[0].exchanges())  # their hosts resolve
        self.given, self.sends = given, 0

    async def send(self, hop: Hop) -> Replayed:
        self.sends += 1
        self.exchanges = [Exchange("GET", hop.url.text, *self.given)]
        return await super().send(hop)


@pytest.mark.parametrize("case", REFUSED_ANSWERS)
async def test_with_a_token_every_call_asks_as_before(case: str) -> None:
    """Mutation: the rule applied to a token."""
    transport = Always(REFUSED_ANSWERS[case])
    checked = connector(every_read()[1], Clock())
    given = source(transport, "ALPHA")
    for count in range(1, 4):
        with pytest.raises(ConnectorError):
            await checked.fetch(given, ISSUE)
        assert transport.sends == count


# --- the tables (decisions 1 and 2) -------------------------------------------------------------

COUNTED = {
    "redirect_limit",
    "redirect_loop",
    "redirect_downgrade",
    "redirect_url",
    "encoding",
    "content_type",
    "headers_too_large",
}


def test_which_reasons_are_a_refusal() -> None:
    every = {*FAILED_REASONS, *REFUSED_REASONS, "too_large"}
    assert every >= COUNTED
    for reason in every:
        found = sign_in_policy.failed_sign_in(reason)
        assert found == ("sign_in" if reason in COUNTED else None), reason


@pytest.mark.parametrize(
    ("code", "media", "found"),
    [
        (200, "application/json", None),
        (200, "text/html", "sign_in"),
        (200, None, "sign_in"),
        (500, "text/html", None),
        (403, "text/html", None),
    ],
)
def test_which_answers_are_not_the_api_s(code: int, media: str | None, found: str | None) -> None:
    response = HttpResponse(code, f"https://{HOST}/x", (), (), 0, media, None, b"")
    assert sign_in_policy.other_than_api(response) == found
