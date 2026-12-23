"""The registered factory of the GitHub connector (M05-6 criterion 1). Synthetic."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.github import GitHubConnector, InstallationTokens
from brain.connectors.github import connector as github
from brain.core.connector_api import Registry, SecretReader
from brain.core.fetch_client import Fetcher


def test_factory_is_cheap(monkeypatch: pytest.MonkeyPatch) -> None:
    touched: list[str] = []

    def read(_: SecretReader, name: str) -> str:
        touched.append("secret")
        raise AssertionError("the factory read a secret")

    async def request(*_: object, **__: object) -> object:
        touched.append("fetch")
        raise AssertionError("the factory fetched")

    monkeypatch.setattr(SecretReader, "read", read)
    monkeypatch.setattr(Fetcher, "request", request)
    monkeypatch.setattr(Fetcher, "get", request)
    registry = Registry()
    registry.register("github", github.factory)
    built = registry.get("github")()
    assert built.connector_type == github.CONNECTOR_TYPE == "github"
    assert built.principal_namespaces == frozenset({"github"})
    assert touched == []


def _tokens(function: Callable[..., Any]) -> InstallationTokens:
    found = inspect.getclosurevars(function).nonlocals["tokens"]
    assert type(found) is InstallationTokens
    return found


def test_factory_builds_default_wiring() -> None:
    first, second = github.factory(), github.factory()
    assert type(first) is GitHubConnector
    assert type(second) is GitHubConnector
    assert first is not second
    for built in (first, second):
        client, git = built._client_factory, built._git_credentials
        assert client.__qualname__ == "default_client_factory.<locals>.build"
        assert git.__qualname__ == "default_git_credentials.<locals>.build"
        assert _tokens(client) is _tokens(git)
    assert _tokens(first._client_factory) is not _tokens(second._client_factory)
