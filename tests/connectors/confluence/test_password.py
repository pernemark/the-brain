"""Sign-in with a user name and a password, for a Confluence without access tokens (M06-18
criterion 1: M06-17 criteria 1, 2, 3, 5 and 6). Synthetic site; the user name and the password are
canaries."""

from __future__ import annotations

import base64
import dataclasses
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.connectors.confluence import sign_in_policy
from brain.connectors.confluence.client import Client, SignIn
from brain.connectors.confluence.config import parse_config
from brain.connectors.confluence.errors import ConfluenceConfigError, ConfluenceError
from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    HttpResponse,
    ItemRef,
    PermissionUnknown,
    Source,
    SourceLimits,
)
from brain.core.fetch_adapters import Hop
from brain.core.secret_refs import SecretReader
from brain.operations import settings_review_policy
from brain.testing.connector_contract import run_contract
from brain.testing.fake_fetch import (
    FAKE_PUBLIC_ADDRESS,
    Exchange,
    Replayed,
    ReplayTransport,
    replay_fetcher,
)

from .kit_scenario import ACTIONS, LIMIT, World, scenario
from .model import never_sleep
from .password_site import PARAMETER, BasicDownloads, PasswordLive, needs_parameter
from .server import (
    BASE,
    NOW,
    basic_site,
    factory,
    restriction,
    source,
    status,
)

pytestmark = pytest.mark.anyio

USERNAME = "CONF-CANARY-200 bot"
PASSWORD = "CONF-CANARY-201-synthetic-password"
BASIC = "Basic " + base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
HEADER = "X-Seraph-LoginReason"
LOCKED = (HEADER, "AUTHENTICATION_DENIED")
SECRETS = {"confluence_password": PASSWORD, "confluence_token": "CONF-CANARY-202-token"}
PAGE = ItemRef("1002", "ALPHA/x")
FILE = ItemRef("att2001", "ALPHA/x")
PERMISSIONS = ("permissions of a page", "permissions of a file")
Call = Callable[[CheckedConnector, Source], Awaitable[object]]
CALLS: dict[str, Call] = {
    "discover": lambda c, s: c.discover(s),
    "changes": lambda c, s: c.changes(s, None),
    "fetch a page": lambda c, s: c.fetch(s, PAGE),
    "fetch a file": lambda c, s: c.fetch(s, FILE),
    "permissions of a page": lambda c, s: c.permissions(s, PAGE),
    "permissions of a file": lambda c, s: c.permissions(s, FILE),
}


def every_read() -> list[Exchange]:
    """A 9.1 site on which every kind of read happens: the space's groups and a restriction with
    another group, so that members are read."""
    site = basic_site()
    site.viewers = {"ALPHA": ["staff", "devs"]}
    site.groups = {"devs": ["u-ann"], "staff": ["u-bob"]}
    site.restrictions = {"1002": restriction(groups=["devs"])}
    return [needs_parameter(e) for e in site.exchanges()]


def password_config(*keys: str, base: str = BASE, username: object = USERNAME) -> dict[str, Any]:
    return {
        "base_url": base,
        "username": username,
        "password_ref": "confluence_password",
        "spaces": [{"key": k} for k in keys or ("ALPHA",)],
    }


def password_source(
    transport: ReplayTransport,
    raw: Mapping[str, Any] | None = None,
    *,
    sid: UUID | None = None,
    allow: Iterable[Mapping[str, Any]] = (),
    limit: int | None = None,
) -> Source:
    sid = sid or uuid4()
    return Source(
        sid,
        "confluence",
        dict(raw) if raw is not None else password_config(),
        SecretReader(SECRETS.__getitem__),
        SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit),
        # The target of the redirect test resolves: followed, the redirect would reach it.
        replay_fetcher(
            transport,
            source_id=sid,
            allow=allow,
            answers={"elsewhere.example.test": (FAKE_PUBLIC_ADDRESS,)},
        ),
    )


class Refusing(BasicDownloads):
    """Answers the request with number ``at`` (from 0) with ``code`` and ``headers``."""

    def __init__(self, at: int, code: int, headers: tuple[tuple[str, str], ...] = ()) -> None:
        super().__init__(every_read())
        self.at, self.code, self.headers = at, code, headers

    async def send(self, hop: Hop) -> Replayed:
        served = self.exchanges
        if len(self.asked) == self.at:
            found = status(hop.url.text, self.code)
            found = dataclasses.replace(found, headers=(*found.headers, *self.headers))
            self.exchanges = [found, *served]
        try:
            return await super().send(hop)
        finally:
            self.exchanges = served


def bench(transport: ReplayTransport) -> tuple[CheckedConnector, Source]:
    return factory(), password_source(transport)


async def requests_of(name: str) -> int:
    transport = BasicDownloads(every_read())
    checked, given = bench(transport)
    await CALLS[name](checked, given)
    return len(transport.asked)


# --- configuration (M06-17 criterion 1) ---------------------------------------------------------

_GOOD = password_config()
_TOKEN = {"base_url": BASE, "token_ref": "confluence_token", "spaces": [{"key": "ALPHA"}]}
BAD: dict[str, dict[str, Any]] = {
    "both ways": {**_GOOD, "token_ref": "confluence_token"},
    "token and user name": {**_TOKEN, "username": USERNAME},
    "token and password": {**_TOKEN, "password_ref": "confluence_password"},
    "user name alone": {k: v for k, v in _GOOD.items() if k != "password_ref"},
    "password alone": {k: v for k, v in _GOOD.items() if k != "username"},
    "neither": {k: v for k, v in _TOKEN.items() if k != "token_ref"},
    "empty password_ref": {**_GOOD, "password_ref": ""},
    "password_ref of no text": {**_GOOD, "password_ref": 7},
    "http": password_config(base="http://wiki.example.test/confluence"),
    "HTTP in capitals": password_config(base="HTTP://wiki.example.test/confluence"),
    **{
        f"user name {name}": password_config(username=value)
        for name, value in {
            "empty": "",
            "of no text": 7,
            "with a colon": "a:b",
            "with a newline": "a\nb",
            "with a newline at the end": "bot\n",
            "with a tab": "a\tb",
            "with a NUL": "a\x00b",
            "with a DEL": "a\x7fb",
            "outside ASCII": "b\u00f6t",
            "with a space first": " bot",
            "with a space last": "bot ",
            "too long": "a" * 256,
        }.items()
    },
}


@pytest.mark.parametrize("name", sorted(BAD))
async def test_a_refused_combination_asks_nothing(name: str) -> None:
    raw = BAD[name]
    with pytest.raises(ConfluenceConfigError):
        parse_config(raw)
    transport = ReplayTransport([])
    given = password_source(transport, raw)
    checked = factory()
    for method, call in CALLS.items():
        expected = PermissionUnknown if method in PERMISSIONS else ConfluenceConfigError
        with pytest.raises(expected):
            await call(checked, given)
    assert transport.asked == []


@pytest.mark.parametrize("username", ["b", "a" * 255, "first last", "bot@example.test", "a;b"])
def test_an_allowed_user_name(username: str) -> None:
    assert parse_config(password_config(username=username)).username == username


def test_a_token_configuration_is_as_before() -> None:
    parsed = parse_config(_TOKEN)
    assert (parsed.base_url, parsed.spaces, parsed.username) == (BASE, ("ALPHA",), None)
    assert parse_config({**_TOKEN, "base_url": "http://wiki.example.test"}).username is None


async def test_the_operator_s_exception_lets_a_token_over_http_and_never_a_password() -> None:
    """Mutation: a password over ``http``."""
    base = "http://wiki.example.test/confluence"
    sid = uuid4()
    allow = [
        {
            "sources": [str(sid)],
            "host": "wiki.example.test",
            "ports": [80],
            "networks": ["100.128.0.0/16"],
            "plain_http_credentials": True,
        }
    ]
    exchange = Exchange("GET", f"{base}/rest/api/space/ALPHA", 500)
    transport = ReplayTransport([exchange])
    token = password_source(transport, {**_TOKEN, "base_url": base}, sid=sid, allow=allow)
    with pytest.raises(ConnectorError):
        await factory().discover(token)
    assert len(transport.sent) == 1  # the exception holds: the token did go out
    plain = ReplayTransport([exchange])
    given = password_source(plain, password_config(base=base), sid=sid, allow=allow)
    with pytest.raises(ConfluenceConfigError):
        await factory().discover(given)
    assert plain.asked == []


# --- requests (M06-17 criterion 2) --------------------------------------------------------------


@pytest.mark.parametrize("name", CALLS)
async def test_every_read_signs_in_with_basic(name: str) -> None:
    transport = BasicDownloads(every_read())
    checked, given = bench(transport)
    await CALLS[name](checked, given)
    assert transport.sent
    for sent in transport.sent:
        assert sent.url.startswith(BASE + "/")
        assert [v for k, v in sent.headers if k.lower() == "authorization"] == [BASIC]


async def test_only_a_download_with_a_password_asks_for_basic() -> None:
    """Confluence reads a Basic credential outside its REST API only when the URL asks for it."""
    transport = BasicDownloads(every_read())
    checked, given = bench(transport)
    await checked.fetch(given, FILE)
    assert [PARAMETER in url for url in transport.urls_asked()] == [False, True]
    plain = ReplayTransport(basic_site().exchanges())
    await factory().fetch(source(plain, "ALPHA"), FILE)
    assert not [url for url in plain.urls_asked() if "os_authType" in url]


@pytest.mark.parametrize("name", CALLS)
async def test_a_redirect_at_any_read_sends_nothing_elsewhere(name: str) -> None:
    for number in range(await requests_of(name)):
        away = (("Location", "https://elsewhere.example.test/login"),)
        transport = Refusing(number, 302, away)
        checked, given = bench(transport)
        with pytest.raises(ConnectorError):
            await CALLS[name](checked, given)
        assert len(transport.asked) == len(transport.sent) == number + 1
        assert all(s.url.startswith(BASE + "/") for s in transport.sent)


# --- refused (M06-17 criterion 3) ---------------------------------------------------------------

REFUSALS: dict[str, tuple[int, tuple[tuple[str, str], ...], str]] = {
    "a 401": (401, (), "sign_in"),
    "a locked 401": (401, (LOCKED,), "sign_in_locked"),
    "a locked 403": (403, (LOCKED,), "sign_in_locked"),
    "a locked 200": (200, (LOCKED,), "sign_in_locked"),
    "a locked 404": (404, (LOCKED,), "sign_in_locked"),
    "a locked 429": (429, (LOCKED, ("Retry-After", "1")), "sign_in_locked"),
    "an unsigned 200": (200, ((HEADER, "AUTHENTICATED_FAILED"),), "sign_in"),
    "a 403 without the right": (403, ((HEADER, "AUTHORISATION_FAILED"),), "sign_in"),
}


@pytest.mark.parametrize("case", REFUSALS)
@pytest.mark.parametrize("name", CALLS)
async def test_a_refused_password_is_sent_once(
    name: str, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Mutation: a request after a ``401``. Never ``ItemDenied`` or ``ItemGone``."""
    code, headers, reason = REFUSALS[case]
    caplog.set_level(logging.DEBUG)
    for number in range(await requests_of(name)):
        caplog.clear()
        transport = Refusing(number, code, headers)
        checked, given = bench(transport)
        expected = PermissionUnknown if name in PERMISSIONS else ConfluenceError
        with pytest.raises(expected) as caught:
            await CALLS[name](checked, given)
        assert type(caught.value) is expected
        if isinstance(caught.value, ConfluenceError):
            assert caught.value.reason == reason
        assert len(transport.asked) == number + 1
        logged = [
            getattr(r, "fields", None)
            for r in caplog.records
            if r.getMessage() == "confluence refused the sign-in"
        ]
        assert logged == [{"reason": reason}]
        assert "AUTHENTICATION" not in caplog.text


@pytest.mark.parametrize("first", CALLS)
async def test_no_later_call_of_the_job_sends_the_password(first: str) -> None:
    """One attempt of a job costs one failed sign-in: the job's connector sends nothing more."""
    transport = Refusing(0, 401)
    checked, given = bench(transport)
    with pytest.raises(ConnectorError):
        await CALLS[first](checked, given)
    for name, call in CALLS.items():
        with pytest.raises(PermissionUnknown if name in PERMISSIONS else ConfluenceError):
            await call(checked, given)
    assert len(transport.asked) == 1
    # Another source of the same instance, and a connector built anew, sign in again.
    await checked.fetch(password_source(transport, sid=uuid4()), PAGE)
    again, _ = bench(transport)
    await again.fetch(given, PAGE)


async def test_a_token_that_is_refused_is_as_before() -> None:
    """The item's own ``401`` stays ``ItemDenied``, and the next call asks."""
    transport = Refusing(0, 401, (LOCKED,))
    checked = factory()
    given = source(transport, "ALPHA")
    with pytest.raises(ConnectorError) as caught:
        await checked.fetch(given, PAGE)
    assert type(caught.value).__name__ == "ItemDenied"
    await checked.fetch(given, PAGE)


# --- no leak (M06-17 criterion 5) ---------------------------------------------------------------


async def _outcome(checked: CheckedConnector, given: Source, name: str) -> str:
    """Everything a caller can read of the call's answer or error."""
    try:
        return repr(await CALLS[name](checked, given))
    except ConnectorError as error:
        chain = (error.__cause__, error.__context__)
        assert chain == (None, None)
        return f"{error} {error!r} {error.args}"


async def test_the_user_name_and_the_password_are_nowhere(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    for name in CALLS:
        for number, code in ((0, 401), (0, 403), (0, 500), (0, 302), (99, 200)):
            transport = Refusing(number, code, (LOCKED,) if code == 403 else ())
            checked, given = bench(transport)
            seen.append(await _outcome(checked, given, name))
            seen.append(f"{given!r} {checked!r}")
    for name, raw in BAD.items():
        with pytest.raises(ConfluenceConfigError) as refused:
            parse_config(raw)
        seen.append(f"{name} {refused.value} {refused.value!r}")
    config = parse_config(password_config())
    given = password_source(ReplayTransport([]))
    client = Client(given, config, "fetch", clock=lambda: NOW, sleep=never_sleep, sign_in=SignIn())
    seen += [repr(config), repr(client), repr(given), repr(SignIn())]
    shown = password_config()
    seen.append(repr([a.as_dict() for a in settings_review_policy.addresses("confluence", shown)]))
    seen.append(repr(settings_review_policy.access("confluence", shown)))
    for record in caplog.records:
        seen.append(f"{record.getMessage()} {record.args} {getattr(record, 'fields', '')}")
    text = " ".join(seen)
    for mark in ("CONF-CANARY-200", "CONF-CANARY-201", BASIC.split()[1]):
        assert mark not in text


@pytest.mark.parametrize(
    ("code", "header", "found"),
    [
        (200, (), None),
        (200, ("OK",), None),
        (200, ("OUT",), None),
        (403, (), None),
        (500, (), None),
        (401, (), "sign_in"),
        (200, ("OK, AUTHENTICATION_DENIED",), "sign_in_locked"),
        (200, ("OUT", "AUTHENTICATION_DENIED"), "sign_in_locked"),
        (200, ("AUTHENTICATED_FAILED",), "sign_in"),
    ],
)
def test_what_is_a_refusal(code: int, header: tuple[str, ...], found: str | None) -> None:
    headers = tuple(("x-seraph-loginreason", value) for value in header)
    response = HttpResponse(code, BASE, (), headers, 0, None, None, b"")
    assert sign_in_policy.refusal(response) == found


# --- contract kit (M06-17 criterion 6) ----------------------------------------------------------


class PasswordWorld(World):
    def __post_init__(self) -> None:
        super().__post_init__()
        self.transport = PasswordLive([], model=self.model)

    def source(self) -> Source:
        raw = password_config(*self.model.configured)
        return password_source(self.transport, raw, limit=LIMIT)


async def test_kit_with_a_user_name_and_a_password() -> None:
    """With a token it is ``test_kit.test_kit_synthetic_reads``."""
    world = PasswordWorld()
    report = await run_contract(world.make_connector, scenario(world))
    assert (report.steps, report.rate_limited) == (len(ACTIONS), 4)
    assert report.fetched > 0
    assert report.evidence > 0
    assert any(PARAMETER in s.url for s in world.transport.sent)
    for sent in world.transport.sent:
        assert dict(sent.headers)["Authorization"] == BASIC
