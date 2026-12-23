"""M05-3 criterion 1: the GitHub source settings (decision 2), with M05-5 criterion 1's App
settings. Synthetic values only."""

from __future__ import annotations

from collections import UserList
from types import MappingProxyType
from typing import Any

import pytest

from brain.connectors.github import (
    ConfigInvalid,
    GitHubConnector,
    InstallationTokens,
    default_client_factory,
)
from brain.connectors.github.rest_errors import CONFIG_REASONS
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import InvalidValue, ItemRef
from tests.connectors.github.app_support import (
    KeyReads,
    app_rig,
    refused_app_settings,
    sync_app_config,
)
from tests.connectors.github.rest_support import Reads
from tests.connectors.github.sync_support import (
    GHES_API,
    config,
    ok,
    record,
    ref,
    repo_url,
    run,
)

pytestmark = pytest.mark.anyio
FULLWIDTH_A = "\uff41"


class Login(str):
    pass


class Entries(list[Any]):
    pass


def orgs(count: int) -> list[dict[str, Any]]:
    return [{"login": f"synthetic-org-{n}", "id": 500 + n} for n in range(count)]


def test_accepted() -> None:
    settings = parse_settings(config())
    assert settings.host == "github.com"
    assert settings.web_origin == "https://github.com"
    assert settings.anonymous_public is True
    assert [(org.login, org.id) for org in settings.organisations] == [("synthetic-org", 500)]
    many = config(api_url="https://ghes.example.test:8443/api/v3", anonymous_public=False)
    many["organisations"] = orgs(100)
    settings = parse_settings(MappingProxyType(many))
    assert settings.host == "ghes.example.test"
    assert settings.web_origin == "https://ghes.example.test:8443"
    assert settings.anonymous_public is False
    assert len(settings.organisations) == 100
    plain = parse_settings(config(api_url=GHES_API))
    assert plain.host == "ghes.example.test"
    assert plain.web_origin == "https://ghes.example.test"
    assert parse_settings(config() | {"organisations": tuple(orgs(1))}).organisations[0].id == 500
    assert repr(settings) == "<SyncSettings>"


def _with(**changes: Any) -> dict[str, Any]:
    value = config()
    for key, given in changes.items():
        if given is _MISSING:
            del value[key]
        else:
            value[key] = given
    return value


def _entry(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"login": "synthetic-org", "id": 500}
    entry.update(changes)
    return _with(organisations=[entry])


_MISSING = object()

REFUSED: dict[str, tuple[Any, str]] = {
    "unknown-key": (config() | {"branch": "main"}, "settings"),
    "not-a-mapping": ([("api_url", "x")], "settings"),
    "public-missing": (_with(anonymous_public=_MISSING), "anonymous_public"),
    "public-1": (_with(anonymous_public=1), "anonymous_public"),
    "public-str": (_with(anonymous_public="true"), "anonymous_public"),
    "public-none": (_with(anonymous_public=None), "anonymous_public"),
    "orgs-missing": (_with(organisations=_MISSING), "organisations"),
    "orgs-empty": (_with(organisations=[]), "organisations"),
    "orgs-101": (_with(organisations=orgs(101)), "organisations"),
    "orgs-dict": (_with(organisations={"login": "synthetic-org", "id": 500}), "organisations"),
    "orgs-generator": (
        _with(organisations=(entry for entry in orgs(1))),
        "organisations",
    ),
    "orgs-list-subclass": (_with(organisations=Entries(orgs(1))), "organisations"),
    "orgs-userlist": (_with(organisations=UserList(orgs(1))), "organisations"),
    "entry-extra-key": (_entry(name="x"), "organisations"),
    "entry-not-object": (_with(organisations=[["synthetic-org", 500]]), "organisations"),
    "login-dash-first": (_entry(login="-x"), "organisations"),
    "login-underscore": (_entry(login="x_y"), "organisations"),
    "login-dot": (_entry(login=".github"), "organisations"),
    "login-40": (_entry(login="a" * 40), "organisations"),
    "login-fullwidth": (_entry(login="synthetic-org" + FULLWIDTH_A), "organisations"),
    "login-subclass": (_entry(login=Login("synthetic-org")), "organisations"),
    "login-newline": (_entry(login="synthetic-org\n"), "organisations"),
    "id-true": (_entry(id=True), "organisations"),
    "id-0": (_entry(id=0), "organisations"),
    "id-negative": (_entry(id=-1), "organisations"),
    "id-2-63": (_entry(id=2**63), "organisations"),
    "id-str": (_entry(id="7"), "organisations"),
    "id-float": (_entry(id=7.0), "organisations"),
    "same-id": (
        _with(organisations=[{"login": "a-org", "id": 7}, {"login": "b-org", "id": 7}]),
        "organisations",
    ),
    "same-login": (
        _with(organisations=[{"login": "a-org", "id": 7}, {"login": "a-org", "id": 8}]),
        "organisations",
    ),
    "ipv4-host": (_with(api_url="https://10.0.0.5/api/v3"), "host"),
    "bad-api-url": (_with(api_url="http://ghes.example.test/api/v3"), "api_url"),
    # M05-5 criterion 1: the authentication mode.
    **refused_app_settings(config()),
}


@pytest.mark.parametrize(("given", "reason"), REFUSED.values(), ids=REFUSED.keys())
async def test_refused(given: Any, reason: str) -> None:
    with pytest.raises(ConfigInvalid) as raised:
        parse_settings(given)
    assert raised.value.reason == reason
    assert str(raised.value) == CONFIG_REASONS[reason]
    if type(given) is not dict:
        return
    try:
        built = run([], settings=given)
    except InvalidValue:
        return  # the Source itself refuses a value that is not plain JSON
    # Through the connector: nothing is read and nothing is requested.
    connector, source = built.connector, built.source
    with pytest.raises(ConfigInvalid):
        await connector.discover(source)
    with pytest.raises(ConfigInvalid):
        await connector.changes(source, None)
    with pytest.raises(ConfigInvalid):
        await connector.fetch(source, ItemRef("repo/1001"))
    with pytest.raises(ConfigInvalid):
        await connector.permissions(source, ItemRef("repo/1001"))
    assert built.reads.count == 0
    assert built.transport.asked == []
    assert built.ticks.calls == 0


def test_logins_compared_exactly() -> None:
    """Two logins that differ only in case are two organisations (mutation: case-fold)."""
    settings = parse_settings(
        _with(
            organisations=[{"login": "Synthetic-Org", "id": 7}, {"login": "synthetic-org", "id": 8}]
        )
    )
    assert [org.login for org in settings.organisations] == ["Synthetic-Org", "synthetic-org"]


def test_no_io_when_built() -> None:
    reads = Reads()
    built = run([], reads=reads)
    GitHubConnector()
    GitHubConnector(now=built.ticks)
    assert reads.count == 0
    assert built.transport.asked == []
    assert built.ticks.calls == 0
    assert repr(GitHubConnector()) == "<GitHubConnector>"


def test_no_io_when_built_in_app_mode() -> None:
    """M05-5 criterion 1: building the connector (and its default client) in App mode reads no
    secret and makes no request."""
    reads = KeyReads()
    built = app_rig([], config=sync_app_config(config()), reads=reads)
    GitHubConnector()
    connector = GitHubConnector(
        client_factory=default_client_factory(
            InstallationTokens(), clock=built.clock, sleep=built.clock.sleep
        )
    )
    built.client()
    assert repr(connector) == "<GitHubConnector>"
    assert reads.count == 0
    assert built.transport.asked == []


async def test_ghes_host_is_derived() -> None:
    """The evidence names the host of ``api_url`` (mutation: configure the host instead)."""
    value = record(1001, visibility="public")
    built = run(
        [ok(repo_url(1001, GHES_API), value)],
        settings=config(api_url=GHES_API, anonymous_public=False),
    )
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert evidence.principal_strings() == ["github:instance-users/ghes.example.test"]
