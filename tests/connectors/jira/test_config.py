"""The Jira source config (M06-6 criterion 2, decision 1). Synthetic."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.jira.config import parse_config
from brain.connectors.jira.errors import JiraConfigError, JiraError
from brain.core.connector_api import ItemRef, PermissionUnknown
from brain.testing.fake_fetch import ReplayTransport

from .server import BASE, FakeSite, config, connector, project, serve, source

pytestmark = pytest.mark.anyio


def _bad() -> dict[str, dict[str, Any]]:
    good = config("ALPHA")
    many = {"key": "K"}
    return {
        "unknown key": {**good, "space": "X"},
        "missing projects": {k: v for k, v in good.items() if k != "projects"},
        "empty projects": {**good, "projects": []},
        "1001 projects": {
            **good,
            "projects": [{"key": f"{many['key']}{n}"} for n in range(1001)],
        },
        "duplicate key": {**good, "projects": [{"key": "ALPHA"}, {"key": "ALPHA"}]},
        "lower-case key": {**good, "projects": [{"key": "alpha"}]},
        "key with a newline": {**good, "projects": [{"key": "ALPHA\n"}]},
        "project with another field": {**good, "projects": [{"key": "ALPHA", "id": "1"}]},
        "base_url with a query": {**good, "base_url": BASE + "?x=1"},
        "base_url with user info": {**good, "base_url": "https://u:p@jira.example.test"},
        "base_url of another scheme": {**good, "base_url": "ftp://jira.example.test"},
        "base_url with a dot segment": {**good, "base_url": "https://jira.example.test/a/../b"},
        "empty token_ref": {**good, "token_ref": ""},
    }


@pytest.mark.parametrize("name", sorted(_bad()))
async def test_bad_config_refused_before_any_request(name: str) -> None:
    raw = _bad()[name]
    with pytest.raises(JiraConfigError):
        parse_config(raw)
    transport = ReplayTransport([])
    given = source(transport, raw=raw)
    checked = connector()
    ref = ItemRef("20000", "ALPHA/ALPHA-1")
    with pytest.raises(JiraConfigError):
        await checked.discover(given)
    with pytest.raises(JiraConfigError):
        await checked.changes(given, None)
    with pytest.raises(JiraConfigError):
        await checked.fetch(given, ref)
    with pytest.raises(PermissionUnknown):
        await checked.permissions(given, ref)
    assert transport.asked == []


def test_good_config() -> None:
    parsed = parse_config(config("ALPHA", "BETA_2", base=BASE + "/"))
    assert parsed.base_url == BASE
    assert parsed.projects == ("ALPHA", "BETA_2")
    assert "ALPHA" not in repr(parsed)


async def test_plain_http_token_is_refused() -> None:
    """An ``http`` base URL is accepted as config, but the fetch layer never sends the token over
    plain HTTP unless the operator allows it for that origin (residual risk, see the PR)."""
    site = FakeSite(projects=[project("10000", "ALPHA")])
    transport = serve(site)
    given = source(transport, "ALPHA", base="http://jira.example.test/jira")
    with pytest.raises(JiraError):
        await connector().discover(given)
    assert transport.sent == []
