"""A connector says that it refuses the settings, and which one (``docs/work/M12-124.md``).

Every registered connector type is asked with synthetic settings and counted fakes: no request, no
DNS question and no secret read happens for settings that its parser refuses.
"""

from __future__ import annotations

import copy
import logging
import pickle
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.connectors.confluence.errors import ConfluenceConfigError
from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError
from brain.connectors.files.errors import ConfigError
from brain.connectors.github import CallInvalid, ConfigInvalid
from brain.connectors.github import api_config_policy as api
from brain.connectors.github.rest_errors import CONFIG_REASONS
from brain.connectors.jira.errors import JiraConfigError
from brain.connectors.jiracloud.errors import JiraCloudConfigError
from brain.connectors.web.config_policy import WebConfigError
from brain.core import connector_api
from brain.testing.connector_contract_failure import ContractFailure
from brain.testing.connector_contract_settings import check_refused
from brain.testing.fake_connector import FakeBackend, FakeConnector, GroupedFakeConnector
from brain.testing.fake_connector import make_source as fake_source
from brain.testing.fake_fetch import (
    FAKE_PUBLIC_ADDRESS,
    FakeResolver,
    Replayed,
    ReplayTransport,
    replay_fetcher,
)
from brain.testing.fake_source import make_source
from brain.testing.local_roots import local_roots_for
from brain.worker.connectors import CONNECTORS

pytestmark = pytest.mark.anyio

CANARY = "canary7f3asecret"
REF = connector_api.ItemRef("an-item", "a/path.txt", "a-revision")
Config = dict[str, Any]

FILES: Config = {
    "backend": "local",
    "root": "/srv/share",
    "base_url": "https://files.example.test/",
}
SMB: Config = {
    "backend": "smb",
    "base_url": "https://files.example.test/",
    "host": "files.example.test",
    "share": "data",
    "username_ref": "u",
    "password_ref": "p",
}
WEB: Config = {"seeds": [{"url": "https://web.example.test/docs/"}]}
GITHUB: Config = {
    "api_url": "https://api.github.com",
    "token_ref": "t",
    "anonymous_public": False,
    "organisations": [{"login": "synthetic", "id": 1}],
}
APP: Config = {
    **{key: value for key, value in GITHUB.items() if key != "token_ref"},
    "app_id": 1,
    "installation_id": 2,
    "private_key_ref": "k",
}
JIRA: Config = {
    "base_url": "https://jira.example.test",
    "token_ref": "t",
    "projects": [{"key": "ABC"}],
}
CONFLUENCE: Config = {
    "base_url": "https://wiki.example.test",
    "token_ref": "t",
    "spaces": [{"key": "ABC"}],
}
PASSWORD = {"username": "someone", "password_ref": "p"}
JIRA_CLOUD: Config = {
    "base_url": "https://site.example.test",
    "account": "someone@example.test",
    "token_ref": "t",
    "projects": [{"key": "ABC"}],
}
CONFLUENCE_CLOUD: Config = {
    "base_url": "https://site.example.test",
    "account": "someone@example.test",
    "token_ref": "t",
    "spaces": [{"key": "ABC"}],
}


def without(config: Config, *keys: str) -> Config:
    return {key: value for key, value in config.items() if key not in keys}


def but(config: Config, **changed: object) -> Config:
    return {**config, **changed}


def password(config: Config, **changed: object) -> Config:
    return {**without(config, "token_ref"), **PASSWORD, **changed}


def _atlassian(good: Config, many: str) -> list[tuple[Config, str | None]]:
    return [
        (without(good, "base_url"), "base_url"),
        (without(good, many), many),
        (without(good, "token_ref"), None),
        (but(good, base_url=1), "base_url"),
        (but(good, base_url="https://x.example.test/?q=1"), "base_url"),
        (but(good, token_ref=""), "token_ref"),
        (but(good, **{many: "ABC"}), many),
        (but(good, **{many: []}), many),
        (but(good, **{many: ["ABC"]}), many),
        (but(good, **{many: [{"key": "a b"}]}), many),
        (password(good, username="a:b"), "username"),
        (password(good, password_ref=""), "password_ref"),
        (password(good, base_url="http://x.example.test"), "base_url"),
        (but(good, username="someone"), None),
    ]


def _cloud(good: Config, many: str) -> list[tuple[Config, str | None]]:
    return [
        *((without(good, key), key) for key in ("base_url", "account", "token_ref", many)),
        (but(good, account="a:b"), "account"),
        (but(good, account=""), "account"),
        (but(good, token_ref=1), "token_ref"),
        (but(good, base_url="http://site.example.test"), "base_url"),
        (but(good, base_url="https://site.example.test/path"), "base_url"),
        (but(good, api_base_url="http://api.example.test"), "api_base_url"),
        (but(good, api_base_url="https://api.example.test/../x"), "api_base_url"),
        (but(good, **{many: [{"key": "a b"}]}), many),
        (but(good, **{many: ()}), many),
    ]


# For every registered type: refused settings, and the setting its calls name.
REFUSED: Mapping[str, list[tuple[Config, str | None]]] = {
    "files": [
        (without(FILES, "backend"), "backend"),
        (but(FILES, backend="ftp"), "backend"),
        (without(FILES, "root"), "root"),
        (without(FILES, "base_url"), "base_url"),
        (but(FILES, root="relative"), "root"),
        (but(FILES, base_url="file:///x"), "base_url"),
        (but(FILES, name=" "), "name"),
        (but(FILES, page_size=0), "page_size"),
        (but(FILES, principal_host="UPPER"), "principal_host"),
        (but(FILES, host="files.example.test"), None),  # the other backend's key
        *((without(SMB, key), key) for key in ("host", "share", "username_ref", "password_ref")),
        (but(SMB, host="Not A Host"), "host"),
        (but(SMB, port=0), "port"),
        (but(SMB, share="C$"), "share"),
        (but(SMB, share_path="a//b"), "share_path"),
        (but(SMB, username_ref=""), "username_ref"),
        (but(SMB, password_ref=1), "password_ref"),
        (but(SMB, domain="a b"), "domain"),
        (but(SMB, share_access=[]), "share_access"),
    ],
    "web": [
        ({}, "seeds"),
        (but(WEB, seeds=[]), "seeds"),
        (but(WEB, include=[]), "include"),
        (but(WEB, exclude=1), "exclude"),
        (but(WEB, max_depth=-1), "max_depth"),
        (but(WEB, max_pages=0), "max_pages"),
        (but(WEB, max_query_variants=0), "max_query_variants"),
        (but(WEB, drop_query_params=[{}]), "drop_query_params"),
        (but(WEB, sort_query=1), "sort_query"),
        (but(WEB, sitemaps=1), "sitemaps"),
        (but(WEB, use_robots_sitemaps=1), "use_robots_sitemaps"),
        (but(WEB, max_sitemaps=-1), "max_sitemaps"),
        (but(WEB, min_delay_seconds=-1), "min_delay_seconds"),
        (but(WEB, max_crawl_delay_seconds=-1), "max_crawl_delay_seconds"),
        (but(WEB, batch_pages=0), "batch_pages"),
    ],
    "github": [
        (but(GITHUB, api_url="http://api.github.com"), "api_url"),
        (but(GITHUB, api_url="https://192.0.2.1"), "api_url"),  # no web host from it
        (without(GITHUB, "anonymous_public"), "anonymous_public"),
        (but(GITHUB, anonymous_public=1), "anonymous_public"),
        (without(GITHUB, "organisations"), "organisations"),
        (but(GITHUB, organisations=[]), "organisations"),
        (without(GITHUB, "token_ref"), None),
        (but(GITHUB, app_id=1), None),
        (but(APP, app_id=0), "app_id"),
        (but(APP, installation_id=True), "installation_id"),
        (but(APP, private_key_ref=1), "private_key_ref"),
    ],
    "jira": _atlassian(JIRA, "projects"),
    "confluence": _atlassian(CONFLUENCE, "spaces"),
    "jiracloud": _cloud(JIRA_CLOUD, "projects"),
    "confluencecloud": _cloud(CONFLUENCE_CLOUD, "spaces"),
}
GOOD: Mapping[str, Config] = {
    "files": FILES,
    "web": WEB,
    "github": GITHUB,
    "jira": JIRA,
    "confluence": CONFLUENCE,
    "jiracloud": JIRA_CLOUD,
    "confluencecloud": CONFLUENCE_CLOUD,
}
FACTORIES = dict(CONNECTORS)
CASES = [(kind, config, setting) for kind, cases in REFUSED.items() for config, setting in cases]


@dataclass
class Counted:
    """A source whose every way out is counted."""

    kind: str
    config: Config
    secrets_read: list[str] = field(default_factory=list)
    transport: ReplayTransport = field(default_factory=lambda: ReplayTransport([]))
    resolver: FakeResolver = field(default_factory=lambda: FakeResolver({}))

    def source(self) -> connector_api.Source:
        def read(name: str) -> str:
            self.secrets_read.append(name)
            return CANARY

        fetcher = replay_fetcher(self.transport, answers=self.resolver)
        return make_source(
            self.kind, self.config, connector_api.SecretReader(read), fetcher=fetcher
        )

    def assert_untouched(self) -> None:
        assert (self.secrets_read, self.transport.asked, self.resolver.calls) == ([], [], [])


def registry() -> connector_api.Registry:
    found = connector_api.Registry()
    for kind, factory in CONNECTORS:
        found.register(kind, factory)
    return found


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("projects", "projects"),
        ("a" * 64, "a" * 64),
        ("page_size2", "page_size2"),
        (None, None),
        (1, None),
        (b"projects", None),
        (type("Text", (str,), {})("projects"), None),
        ("a" * 65, None),
        ("", None),
        ("Projects", None),
        ("a.b", None),
        ("a\x00", None),
        ("a\n", None),
        ("_a", None),
    ],
)
def test_the_constructor(given: object, kept: str | None) -> None:
    for error in (
        connector_api.SettingsRefused("fixed", given),
        connector_api.PermissionSettingsRefused("fixed", given),
    ):
        for same in (error, pickle.loads(pickle.dumps(error)), copy.copy(error)):
            assert type(same) is type(error)
            assert (str(same), same.setting) == ("fixed", kept)
    assert issubclass(connector_api.SettingsRefused, connector_api.ConnectorError)
    assert issubclass(connector_api.PermissionSettingsRefused, connector_api.PermissionUnknown)


@pytest.mark.parametrize(
    "error",
    [
        ConfigError("root"),
        WebConfigError("fixed", "seeds"),
        ConfigInvalid("auth", "private_key_ref"),
        ConfigInvalid("host"),
        ConfluenceConfigError("space"),
        JiraConfigError("config", "projects"),
        ConfluenceCloudConfigError("site"),
        JiraCloudConfigError("project"),
    ],
)
def test_a_connector_error_survives_pickle_and_copy(error: connector_api.SettingsRefused) -> None:
    for same in (pickle.loads(pickle.dumps(error)), copy.copy(error)):
        assert type(same) is type(error)
        assert (str(same), same.setting) == (str(error), error.setting)
        assert error.setting is not None


@pytest.mark.parametrize(
    ("error", "setting"),
    [
        (ConfluenceConfigError("space"), "spaces"),
        (JiraConfigError("project"), "projects"),
        (ConfluenceCloudConfigError("space"), "spaces"),
        (ConfluenceCloudConfigError("site"), "api_base_url"),
        (JiraCloudConfigError("project"), "projects"),
        (JiraCloudConfigError("site"), "api_base_url"),
        (JiraCloudConfigError("config"), None),
    ],
)
def test_what_the_source_does_not_have_names_its_setting(
    error: connector_api.SettingsRefused, setting: str | None
) -> None:
    assert error.setting == setting


def test_every_github_reason_is_settings_or_a_call() -> None:
    settings: dict[str, str | None] = {
        "api_url": "api_url",
        "host": "api_url",
        "settings": None,
        "anonymous_public": "anonymous_public",
        "organisations": "organisations",
        "auth": None,
        "app_id": "app_id",
        "installation_id": "installation_id",
    }
    calls = {"path", "query", "credential", "private_key"}
    assert set(settings) | calls == set(CONFIG_REASONS)
    for reason, setting in settings.items():
        refused = ConfigInvalid(reason)
        assert isinstance(refused, connector_api.SettingsRefused)
        assert (refused.setting, str(refused)) == (setting, CONFIG_REASONS[reason])
        with pytest.raises(ValueError, match="unknown"):
            CallInvalid(reason)
    for reason in calls:
        other = CallInvalid(reason)
        assert not isinstance(other, connector_api.SettingsRefused)
        assert str(other) == CONFIG_REASONS[reason]
        with pytest.raises(ValueError, match="unknown"):
            ConfigInvalid(reason)


def test_a_part_of_a_request_is_no_setting() -> None:
    base = api.api_base("https://api.github.com")
    for segments, query in (((".",), ()), (("user",), (("A", "b"),))):
        with pytest.raises(CallInvalid) as raised:
            api.url(base, segments, query)
        assert not isinstance(raised.value, connector_api.SettingsRefused)


def test_every_registered_type_is_in_the_table() -> None:
    types = {kind for kind, _ in CONNECTORS}
    assert set(REFUSED) == types == set(GOOD)


@pytest.mark.parametrize(("kind", "config", "setting"), CASES)
async def test_every_call_refuses_before_any_request(
    kind: str, config: Config, setting: str | None
) -> None:
    counted = Counted(kind, config)
    assert await check_refused(FACTORIES[kind](), counted.source(), REF) == setting
    counted.assert_untouched()
    wrapped: Any = registry().get(kind)()  # its batches are the core's own types
    assert await check_refused(wrapped, counted.source(), REF) == setting
    counted.assert_untouched()


def _chain(error: BaseException) -> list[BaseException]:
    found: list[BaseException] = []
    waiting = [error]
    while waiting:
        one = waiting.pop()
        found.append(one)
        waiting += [e for e in (one.__cause__, one.__context__) if e is not None and e not in found]
    return found


def _leaks(error: BaseException) -> bool:
    return any(
        CANARY in text
        for one in _chain(error)
        for text in (
            str(one),
            repr(one),
            repr(one.args),
            repr(getattr(one, "setting", None)),
            repr(vars(one)),
        )
    )


def _with_canary(kind: str) -> list[Config]:
    good = GOOD[kind]
    return [
        but(good, **{CANARY: "x"}),
        but(good, **{CANARY: CANARY}),
        *(but(good, **{key: CANARY}) for key in good if key != "token_ref"),
        *(but(good, **{key: [{CANARY: CANARY}]}) for key in good),
    ]


async def _error_of(
    connector: connector_api.Connector, source: connector_api.Source
) -> Exception | None:
    """What ``discover`` raises: a canary in a good form goes on to fakes that answer nothing."""
    try:
        await connector.discover(source)
    except Exception as error:
        return error
    return None


@pytest.mark.parametrize("kind", sorted(GOOD))
async def test_nothing_of_the_settings_is_in_the_error_or_a_log(
    kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connector = FACTORIES[kind]()
    refused = 0
    for config in _with_canary(kind):
        counted = Counted(kind, config)
        error = await _error_of(connector, counted.source())
        assert error is None or not _leaks(error)
        if isinstance(error, connector_api.SettingsRefused):
            refused += 1
            counted.assert_untouched()
    assert refused >= 2
    assert all(CANARY not in f"{r.getMessage()} {vars(r)}" for r in caplog.records)


@pytest.mark.parametrize("kind", sorted(GOOD))
async def test_an_unknown_key_is_not_named(kind: str) -> None:
    counted = Counted(kind, but(GOOD[kind], **{CANARY: "x"}))
    assert await check_refused(FACTORIES[kind](), counted.source(), REF) is None


class Answering(ReplayTransport):
    """Answers every request with one status, or does not answer at all (``status`` 0)."""

    def __init__(self, status: int) -> None:
        super().__init__([])
        self.status = status

    async def send(self, hop: Any) -> Replayed:
        self.asked.append(hop)
        if not self.status:
            raise connector_api.FetchFailed("connect")
        return Replayed(self.status, (("Retry-After", "86400"),), b"")


def _secret(name: str) -> str:
    return "synthetic-secret-value"


def _no_secret(name: str) -> str:
    raise connector_api.SecretUnavailable("the secret is not there")


@pytest.mark.parametrize("kind", ["jira", "github"])
@pytest.mark.parametrize("case", ["silent", "sign_in", "limit", "address", "secret"])
async def test_what_is_not_the_settings(kind: str, case: str) -> None:
    host = "jira.example.test" if kind == "jira" else "api.github.com"
    address = "127.0.0.1" if case == "address" else FAKE_PUBLIC_ADDRESS
    transport = Answering({"silent": 0, "sign_in": 401, "limit": 429}.get(case, 200))
    fetcher = replay_fetcher(transport, answers={host: (address,)})
    reader = connector_api.SecretReader(_no_secret if case == "secret" else _secret)
    source = make_source(kind, GOOD[kind], reader, fetcher=fetcher)
    with pytest.raises(connector_api.ConnectorError) as raised:
        await FACTORIES[kind]().discover(source)
    assert not isinstance(raised.value, connector_api.SettingsRefused)
    if case == "secret":
        assert isinstance(raised.value, connector_api.SecretUnavailable)
    if case == "limit":
        assert isinstance(raised.value, connector_api.RateLimited)


@pytest.mark.parametrize(
    ("config", "allowed", "expected"),
    [
        (FILES, "/srv/share", connector_api.ConnectorError),  # not there
        (FILES, "/srv/other", connector_api.LocalRootRefused),
        (SMB, "/srv/share", connector_api.ConnectorError),  # no secret
    ],
)
async def test_a_share_that_is_not_there_is_not_the_settings(
    config: Config, allowed: str, expected: type[Exception]
) -> None:
    source = make_source("files", config, local_roots=local_roots_for(allowed))
    with pytest.raises(expected) as raised:
        await FACTORIES["files"]().discover(source)
    assert not isinstance(raised.value, connector_api.SettingsRefused)


@pytest.mark.parametrize("make", [FakeConnector, GroupedFakeConnector])
async def test_the_fake_refuses_and_the_guard_passes_it_on(make: type[FakeConnector]) -> None:
    source = fake_source(config={"refused": True})
    assert await check_refused(make(FakeBackend()), source, REF) == "refused"


class _Lenient(FakeConnector):
    async def fetch(
        self, source: connector_api.Source, item_ref: connector_api.ItemRef
    ) -> connector_api.FetchedItem:
        raise connector_api.ConnectorError("not saying so")


async def test_the_kit_notices_a_call_that_does_not_say_so() -> None:
    source = fake_source(config={"refused": True})
    with pytest.raises(ContractFailure, match=r"\[settings-refused\] fetch"):
        await check_refused(_Lenient(FakeBackend()), source, REF)
