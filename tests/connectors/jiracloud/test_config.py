"""Configuration and credential (M06-12 criteria 1 and 2). Synthetic, ``.test`` hosts."""

from __future__ import annotations

import base64
import logging
from collections.abc import Awaitable

import pytest

from brain.connectors.jiracloud.config import parse_config
from brain.connectors.jiracloud.errors import JiraCloudConfigError, JiraCloudError
from brain.core.connector_api import ConnectorError, ItemRef, PermissionUnknown

from .site import (
    ACCOUNT,
    BASE,
    GATEWAY,
    GATEWAY_HOST,
    HOST,
    TOKEN,
    config,
    connector,
    small_site,
    source,
    transport,
)

pytestmark = pytest.mark.anyio

ITEM = ItemRef("20001", "ALPHA/ALPHA-1")
REFUSED = [
    {"base_url": f"http://{HOST}"},
    {"base_url": f"https://{HOST}/"},
    {"base_url": f"https://{HOST}/jira"},
    {"base_url": f"https://user@{HOST}"},
    {"base_url": f"https://{HOST}?a=1"},
    {"base_url": f"https://{HOST}#a"},
    {"base_url": 1},
    {"api_base_url": f"http://{GATEWAY_HOST}/ex"},
    {"api_base_url": f"https://user@{GATEWAY_HOST}/ex"},
    {"api_base_url": f"https://{GATEWAY_HOST}/ex?a=1"},
    {"api_base_url": f"https://{GATEWAY_HOST}/ex/../x"},
    {"api_base_url": f"https://{GATEWAY_HOST}//ex"},
    {"api_base_url": None},
    {"account": ""},
    {"account": "a:b"},
    {"account": "a\nb"},
    {"account": " a"},
    {"account": 1},
    {"token_ref": ""},
    {"token_ref": None},
    {"projects": []},
    {"projects": [{"key": "a"}]},
    {"projects": [{"key": "ALPHA"}, {"key": "ALPHA"}]},
    {"projects": [{"key": "ALPHA", "x": 1}]},
    {"username": "x"},
]


@pytest.mark.parametrize("change", REFUSED, ids=[str(c)[:60] for c in REFUSED])
async def test_refused_before_any_request(change: dict[str, object]) -> None:
    wire = transport(small_site())
    jira, src = connector(), source(wire, config() | change)
    with pytest.raises(ConnectorError) as discover:
        await jira.discover(src)
    with pytest.raises(ConnectorError):
        await jira.changes(src, None)
    with pytest.raises(ConnectorError):
        await jira.fetch(src, ITEM)
    with pytest.raises(PermissionUnknown):
        await jira.permissions(src, ITEM)
    assert wire.asked == []
    assert TOKEN not in repr(discover.value)


@pytest.mark.parametrize("missing", ["base_url", "account", "token_ref", "projects"])
def test_missing_key(missing: str) -> None:
    raw = config()
    del raw[missing]
    with pytest.raises(JiraCloudConfigError):
        parse_config(raw)


def test_accepted() -> None:
    plain = parse_config(config())
    assert (plain.api, plain.origin, plain.gateway) == (BASE, BASE, False)
    gateway = parse_config(config(api_base_url=GATEWAY + "/"))
    assert (gateway.api, gateway.origin) == (GATEWAY, f"https://{GATEWAY_HOST}")
    assert gateway.instance == plain.instance  # from base_url alone
    assert ACCOUNT not in repr(plain) + repr(gateway)


def _basic() -> str:
    return "Basic " + base64.b64encode(f"{ACCOUNT}:{TOKEN}".encode()).decode()


@pytest.mark.parametrize("api", [BASE, GATEWAY], ids=["site", "gateway"])
async def test_credential_goes_to_one_origin(api: str) -> None:
    site = small_site()
    site.api = api
    wire = transport(site)
    raw = config() if api == BASE else config(api_base_url=api)
    jira, src = connector(), source(wire, raw)
    found = await jira.discover(src)
    await jira.changes(src, None)
    await jira.fetch(src, ITEM)
    await jira.permissions(src, ITEM)
    assert found.items
    assert all(hop.url.startswith(api + "/rest/api/2/") for hop in wire.sent)
    assert {hop.header("authorization") for hop in wire.sent} == {_basic()}


async def test_credential_refuses_another_origin() -> None:
    """Were a request built for the other address, the fetch layer would send it no credential."""
    wire = transport(small_site())
    wire.site.api = GATEWAY
    src = source(wire, config(api_base_url=GATEWAY))
    await connector().discover(src)
    assert not [hop for hop in wire.sent if hop.url.startswith(BASE)]


@pytest.mark.parametrize("location", [f"{BASE}/login", "https://api.example.test/login"])
async def test_redirect_is_an_error(location: str) -> None:
    site = small_site()
    site.override = {"/myself": (302, {}, (("Location", location),))}
    wire = transport(site)
    jira, src = connector(), source(wire)
    with pytest.raises(JiraCloudError):
        await jira.discover(src)
    assert [hop.url for hop in wire.sent] == [f"{BASE}/rest/api/2/myself"]
    with pytest.raises(ConnectorError):  # not sent again in this job
        await jira.discover(src)
    assert len(wire.sent) == 1


async def test_refused_token_is_not_sent_again() -> None:
    site = small_site()
    site.override = {"rest/api/2/": (401, {})}
    wire = transport(site)
    jira, src = connector(), source(wire)
    with pytest.raises(JiraCloudError):
        await jira.discover(src)
    for _ in range(3):
        with pytest.raises(PermissionUnknown):
            await jira.permissions(src, ITEM)
        with pytest.raises(JiraCloudError):
            await jira.fetch(src, ITEM)
    assert len(wire.sent) == 1


async def _failure(call: Awaitable[object]) -> list[str]:
    """What the error of ``call`` shows, when it fails."""
    try:
        await call
    except Exception as error:
        return [str(error), repr(error), repr(error.__cause__), repr(error.__context__)]
    return []


@pytest.mark.parametrize("status", [200, 302, 400, 401, 403, 404, 429, 500, 503])
async def test_nothing_secret_in_errors_and_logs(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    echoed = {"message": f"{TOKEN} {ACCOUNT} {_basic()}"}
    headers = (("X-Echo", f"{TOKEN} {ACCOUNT}"),)
    seen: list[str] = []
    for text in ("/myself", "/search/jql", "permissionscheme", "/comment"):
        site = small_site()
        site.override = {text: (status, echoed, headers)}
        jira, src = connector(), source(transport(site))
        calls = (
            jira.discover(src),
            jira.changes(src, None),
            jira.fetch(src, ITEM),
            jira.permissions(src, ITEM),
        )
        for call in calls:
            seen.extend(await _failure(call))
    seen.extend(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in caplog.records)
    seen.extend((repr(jira), repr(src)))
    for text in seen:
        for secret in (TOKEN, ACCOUNT, _basic().split()[1]):
            assert secret not in text
