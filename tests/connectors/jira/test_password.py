"""Sign-in with a user name and a password, for a Jira without access tokens (M06-17 criteria 1 to
5). Synthetic site; the user name and the password are canaries."""

from __future__ import annotations

import base64
import dataclasses
import logging
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.connectors.jira import sign_in_policy
from brain.connectors.jira.client import Client, SignIn, Waits
from brain.connectors.jira.config import parse_config
from brain.connectors.jira.errors import JiraConfigError, JiraError
from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    HttpResponse,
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
from .limit_support import CALLS, COMMENT, ISSUE, PERMISSIONS, Clock, every_read
from .server import BASE, connector, factory_connector, group, source, status, user, values

pytestmark = pytest.mark.anyio
USERNAME = "JIRA-CANARY-200 bot"
PASSWORD = "JIRA-CANARY-201-synthetic-password"
BASIC = "Basic " + base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
HEADER = "X-Seraph-LoginReason"
LOCKED = (HEADER, "AUTHENTICATION_DENIED")
SECRETS = {"jira_password": PASSWORD, "jira_token": "JIRA-CANARY-202-token"}


def password_config(*keys: str, base: str = BASE, username: object = USERNAME) -> dict[str, Any]:
    return {
        "base_url": base,
        "username": username,
        "password_ref": "jira_password",
        "projects": [{"key": k} for k in keys or ("ALPHA",)],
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
        "jira",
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


class Refusing(ReplayTransport):
    """Answers the request with number ``at`` (from 0) with ``answer``, built for its URL."""

    def __init__(self, at: int, code: int, headers: tuple[tuple[str, str], ...] = ()) -> None:
        super().__init__(every_read()[0].exchanges())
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
    clock = Clock()
    return connector(every_read()[1], clock, clock.sleep), password_source(transport)


async def requests_of(name: str) -> int:
    transport = ReplayTransport(every_read()[0].exchanges())
    checked, given = bench(transport)
    await CALLS[name](checked, given)
    return len(transport.asked)


# --- configuration (criterion 1) ----------------------------------------------------------------

_GOOD = password_config()
_TOKEN = {"base_url": BASE, "token_ref": "jira_token", "projects": [{"key": "ALPHA"}]}
BAD: dict[str, dict[str, Any]] = {
    "both ways": {**_GOOD, "token_ref": "jira_token"},
    "token and user name": {**_TOKEN, "username": USERNAME},
    "token and password": {**_TOKEN, "password_ref": "jira_password"},
    "user name alone": {k: v for k, v in _GOOD.items() if k != "password_ref"},
    "password alone": {k: v for k, v in _GOOD.items() if k != "username"},
    "neither": {k: v for k, v in _TOKEN.items() if k != "token_ref"},
    "empty password_ref": {**_GOOD, "password_ref": ""},
    "password_ref of no text": {**_GOOD, "password_ref": 7},
    "http": password_config(base="http://jira.example.test/jira"),
    "HTTP in capitals": password_config(base="HTTP://jira.example.test/jira"),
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
    with pytest.raises(JiraConfigError):
        parse_config(raw)
    transport = ReplayTransport([])
    given = password_source(transport, raw)
    checked = connector()
    for method, call in CALLS.items():
        with pytest.raises(PermissionUnknown if method in PERMISSIONS else JiraConfigError):
            await call(checked, given)
    assert transport.asked == []


@pytest.mark.parametrize("username", ["b", "a" * 255, "first last", "bot@example.test", "a;b"])
def test_an_allowed_user_name(username: str) -> None:
    assert parse_config(password_config(username=username)).username == username


def test_a_token_configuration_is_as_before() -> None:
    parsed = parse_config(_TOKEN)
    assert (parsed.base_url, parsed.projects, parsed.username) == (BASE, ("ALPHA",), None)
    assert parse_config({**_TOKEN, "base_url": "http://jira.example.test"}).username is None


async def test_the_operator_s_exception_lets_a_token_over_http_and_never_a_password() -> None:
    """Mutation: a password over ``http``."""
    base = "http://jira.example.test/jira"
    sid = uuid4()
    allow = [
        {
            "sources": [str(sid)],
            "host": "jira.example.test",
            "ports": [80],
            "networks": ["100.128.0.0/16"],
            "plain_http_credentials": True,
        }
    ]
    exchange = Exchange("GET", f"{base}/rest/api/2/project/ALPHA", 500)
    transport = ReplayTransport([exchange])
    token = password_source(transport, {**_TOKEN, "base_url": base}, sid=sid, allow=allow)
    with pytest.raises(ConnectorError):
        await connector().discover(token)
    assert len(transport.sent) == 1  # the exception holds: the token did go out
    plain = ReplayTransport([exchange])
    given = password_source(plain, password_config(base=base), sid=sid, allow=allow)
    with pytest.raises(JiraConfigError):
        await connector().discover(given)
    assert plain.asked == []


# --- requests (criterion 2) ---------------------------------------------------------------------


@pytest.mark.parametrize("name", CALLS)
async def test_every_read_signs_in_with_basic(name: str) -> None:
    transport = ReplayTransport(every_read()[0].exchanges())
    checked, given = bench(transport)
    await CALLS[name](checked, given)
    assert transport.sent
    for sent in transport.sent:
        assert sent.url.startswith(BASE + "/rest/api/2/")
        assert [v for k, v in sent.headers if k.lower() == "authorization"] == [BASIC]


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


# --- refused (criterion 3) ----------------------------------------------------------------------

REFUSALS: dict[str, tuple[int, tuple[tuple[str, str], ...], str]] = {
    "a 401": (401, (), "sign_in"),
    "a locked 401": (401, (LOCKED,), "sign_in_locked"),
    "a locked 403": (403, (LOCKED,), "sign_in_locked"),
    "a locked 200": (200, (LOCKED,), "sign_in_locked"),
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
        expected = PermissionUnknown if name in PERMISSIONS else JiraError
        with pytest.raises(expected) as caught:
            await CALLS[name](checked, given)
        assert type(caught.value) is expected
        if isinstance(caught.value, JiraError):
            assert caught.value.reason == reason
        assert len(transport.asked) == number + 1
        logged = [
            getattr(r, "fields", None)
            for r in caplog.records
            if r.getMessage() == "jira refused the sign-in"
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
        with pytest.raises(PermissionUnknown if name in PERMISSIONS else JiraError):
            await call(checked, given)
    assert len(transport.asked) == 1
    # Another source of the same instance, and a connector built anew, sign in again.
    await checked.fetch(password_source(transport, password_config(), sid=uuid4()), ISSUE)
    again, _ = bench(transport)
    await again.fetch(given, ISSUE)


async def test_a_token_that_is_refused_is_as_before() -> None:
    """Decision 1: the item's own ``401`` stays ``ItemDenied``, and the next call asks."""
    transport = Refusing(0, 401, (LOCKED,))
    checked = connector(every_read()[1], Clock())
    given = source(transport, "ALPHA")
    with pytest.raises(ConnectorError) as caught:
        await checked.fetch(given, COMMENT)
    assert type(caught.value).__name__ != "JiraError"
    await checked.fetch(given, COMMENT)


# --- older versions (criterion 4) ---------------------------------------------------------------


@pytest.mark.parametrize("answer", ["no user resource", "no key", "no state", "a state"])
async def test_without_the_state_of_a_user_nobody_is_named(answer: str) -> None:
    """The reference of 8.5: projects, issues and comments are synced and visible to groups.
    Mutation: an unknown state taken as active."""
    site, _ = every_read()
    site.grants["10000"] = [
        {"holder": {"type": "group", "parameter": "readers"}, "permission": "BROWSE_PROJECTS"},
        {
            "holder": {"type": "user", "user": {"key": "u9", "name": "nine"}},
            "permission": "BROWSE_PROJECTS",
        },
    ]
    users: dict[str, dict[str, Any]] = {
        "no user resource": {"u9": 404},
        "no key": {"u9": {"name": "nine", "active": True}},
        "no state": {"u9": {"key": "u9", "name": "nine"}},
        "a state": {"u9": {"key": "u9", "active": True}},
    }
    site.users = users[answer]
    site.issues[0]["fields"]["security"] = None
    site.comments["20000"][0].pop("visibility")
    transport = ReplayTransport(site.exchanges())
    given = password_source(transport)
    checked = factory_connector()
    found = (await checked.discover(given)).discovery
    ids = {item.ref.external_id for item in found.items}
    assert {"project:10000", "20000", "20001", "comment:30000", "comment:30001"} == ids
    assert (await checked.changes(given, None)).complete
    named = {user("u9")} if answer == "a state" else set()
    for item in found.items:
        await checked.fetch(given, item.ref)
        evidence = await checked.permissions(given, item.ref)
        assert values(evidence) == {group("readers")} | named, item.ref.external_id


# --- no leak (criterion 5) ----------------------------------------------------------------------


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
        with pytest.raises(JiraConfigError) as refused:
            parse_config(raw)
        seen.append(f"{name} {refused.value} {refused.value!r}")
    config = parse_config(password_config())
    given = password_source(ReplayTransport([]))
    waits = Waits(Clock(), Clock().sleep)
    client = Client(given, config, "fetch", waits, sign_in=SignIn())
    seen += [repr(config), repr(client), repr(given), repr(SignIn())]
    shown = password_config()
    seen.append(repr(settings_review_policy.addresses("jira", shown)))
    seen.append(repr([a.as_dict() for a in settings_review_policy.addresses("jira", shown)]))
    seen.append(repr(settings_review_policy.access("jira", shown)))
    for record in caplog.records:
        seen.append(f"{record.getMessage()} {record.args} {getattr(record, 'fields', '')}")
    text = " ".join(seen)
    for mark in ("JIRA-CANARY-200", "JIRA-CANARY-201", BASIC.split()[1]):
        assert mark not in text


@pytest.mark.parametrize(
    ("status_code", "header", "found"),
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
def test_what_is_a_refusal(status_code: int, header: tuple[str, ...], found: str | None) -> None:
    headers = tuple(("x-seraph-loginreason", value) for value in header)
    response = HttpResponse(status_code, BASE, (), headers, 0, None, None, b"")
    assert sign_in_policy.refusal(response) == found


# --- contract kit (criterion 6) -----------------------------------------------------------------


class PasswordWorld(World):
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
    assert world.transport.sent
    for sent in world.transport.sent:
        assert dict(sent.headers)["Authorization"] == BASIC
