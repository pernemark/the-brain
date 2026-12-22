"""M05-5 criterion 1: choosing the authentication and wiring it (decisions 1 and 2).

Synthetic values only; generated keys; the replay transport.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

import brain.connectors.github as github
from brain.connectors.github import (
    AppCredentials,
    ConfigInvalid,
    GitHubClient,
    GitHubConnector,
    InstallationTokens,
    TokenCredentials,
    credentials_for,
    default_client_factory,
)
from brain.connectors.github.api_config_policy import api_base
from brain.connectors.github.app_config_policy import auth_mode
from brain.connectors.github.rest_errors import CONFIG_REASONS
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import InvalidValue, ItemRef, Source
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.app_support import (
    APP_ID,
    INSTALLATION_ID,
    KEY_NAME,
    TOKEN,
    KeyReads,
    app_config,
    app_rig,
    bearer,
    minted,
    refused_app_settings,
    sync_app_config,
)
from tests.connectors.github.rest_support import Clock
from tests.connectors.github.sync_support import config, org_exchanges, record

pytestmark = pytest.mark.anyio
PACKAGE = Path(github.__file__).resolve().parent
REFUSED = refused_app_settings(config())


def test_token_ref_alone_gives_token_credentials() -> None:
    built = app_rig([], config=config())
    assert auth_mode(built.source.config) is None
    provider = credentials_for(
        built.source,
        api_base(built.source.config["api_url"]),
        tokens=InstallationTokens(),
        clock=built.clock,
        sleep=built.clock.sleep,
    )
    assert type(provider) is TokenCredentials


def test_app_keys_give_app_credentials() -> None:
    built = app_rig([], config=sync_app_config(config()))
    settings = auth_mode(built.source.config)
    assert settings is not None
    assert (settings.app_id, settings.installation_id, settings.private_key_ref) == (
        APP_ID,
        INSTALLATION_ID,
        KEY_NAME,
    )
    assert repr(settings) == "<AppSettings>"
    provider = credentials_for(
        built.source,
        api_base(built.source.config["api_url"]),
        tokens=InstallationTokens(),
        clock=built.clock,
        sleep=built.clock.sleep,
    )
    assert type(provider) is AppCredentials
    assert parse_settings(built.source.config).host == "github.com"
    assert built.reads.count == 0
    assert built.transport.asked == []


def test_largest_ids_are_accepted() -> None:
    biggest = 2**53 - 1
    settings = auth_mode(app_config(app_id=biggest, installation_id=biggest))
    assert settings is not None
    assert (settings.app_id, settings.installation_id) == (biggest, biggest)


@pytest.mark.parametrize(("given", "reason"), REFUSED.values(), ids=REFUSED.keys())
async def test_refused_through_the_default_factory(given: dict[str, Any], reason: str) -> None:
    """Each refusal comes from the settings parse, before any secret read or request, also with
    the default client factory (no fallback to ``token_ref``)."""
    with pytest.raises(ConfigInvalid) as raised:
        parse_settings(given)
    assert raised.value.reason == reason
    assert str(raised.value) == CONFIG_REASONS[reason]
    reads = KeyReads()
    built = app_rig([minted()], config=given, reads=reads)
    connector = GitHubConnector(
        client_factory=default_client_factory(
            InstallationTokens(), clock=built.clock, sleep=built.clock.sleep
        )
    )
    with pytest.raises(ConfigInvalid):
        await connector.discover(built.source)
    with pytest.raises(ConfigInvalid):
        await connector.changes(built.source, None)
    with pytest.raises(ConfigInvalid):
        await connector.permissions(built.source, ItemRef("repo/1001"))
    assert reads.count == 0
    assert built.transport.asked == []


def test_refused_by_credentials_for() -> None:
    """``credentials_for`` itself refuses a configuration with no mode or both."""
    for given in (REFUSED["auth-neither"][0], REFUSED["auth-all-and-token"][0]):
        built = app_rig([], config=given)
        with pytest.raises(ConfigInvalid) as raised:
            credentials_for(
                built.source,
                api_base(given["api_url"]),
                tokens=InstallationTokens(),
                clock=built.clock,
                sleep=built.clock.sleep,
            )
        assert raised.value.reason == "auth"


def _discover_exchanges() -> list[Exchange]:
    # Listed disabled: no Git part (M05-4), so only the REST client mints.
    return org_exchanges([record(1001, disabled=True), record(1002, disabled=True)])


async def test_two_connectors_do_not_share_a_cache() -> None:
    exchanges = [*_discover_exchanges(), *_discover_exchanges(), minted(times=2)]
    built = app_rig(exchanges, config=sync_app_config(config()))
    first = GitHubConnector(
        client_factory=default_client_factory(
            InstallationTokens(), clock=built.clock, sleep=built.clock.sleep
        )
    )
    second = GitHubConnector(
        client_factory=default_client_factory(
            InstallationTokens(), clock=built.clock, sleep=built.clock.sleep
        )
    )
    await first.discover(built.source)
    assert len(built.posts()) == 1
    await second.discover(built.source)
    assert len(built.posts()) == 2
    for hop in built.gets():
        assert bearer(hop) == TOKEN


async def test_default_instances_do_not_share_a_cache() -> None:
    """``GitHubConnector()`` itself: each instance builds its own cache (the real clock is used,
    and the fixture's ``expires_at`` is far enough ahead of it)."""
    far = "2099-01-01T00:00:00Z"
    exchanges = [
        *(e for _ in range(3) for e in _discover_exchanges()),
        minted(expires_at=far, times=2),
    ]
    built = app_rig(exchanges, config=sync_app_config(config()))
    first, second = GitHubConnector(), GitHubConnector()
    await first.discover(built.source)
    await second.discover(built.source)
    assert len(built.posts()) == 2
    await first.discover(built.source)  # the first instance's cache still holds its token
    assert len(built.posts()) == 2
    built.transport.assert_all_used()


def test_no_module_level_token_cache() -> None:
    """An AST check: ``InstallationTokens(...)`` is called only inside a function."""
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        nested: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                nested.update(id(inner) for inner in ast.walk(node))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name == "InstallationTokens":
                assert id(node) in nested, f"{path.name} builds a module-level cache"


async def test_injected_client_factory_replaces_the_default() -> None:
    built = app_rig([], config=sync_app_config(config()))
    seen: list[Source] = []

    def factory(source: Source) -> GitHubClient:
        seen.append(source)
        raise InvalidValue("synthetic factory")

    connector = GitHubConnector(client_factory=factory)
    with pytest.raises(InvalidValue):
        await connector.discover(built.source)
    assert seen == [built.source]
    assert built.reads.count == 0
    assert built.transport.asked == []


def test_default_client_factory_checks_its_arguments() -> None:
    with pytest.raises(InvalidValue):
        default_client_factory(object())  # type: ignore[arg-type]
    build = default_client_factory(InstallationTokens(), clock=Clock())
    with pytest.raises(InvalidValue):
        build(object())  # type: ignore[arg-type]
