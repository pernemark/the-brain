"""The connector class and its factory (M06-6 criterion 1, decisions 2 and 13). Synthetic."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import brain.connectors.jira.connector as module
from brain.connectors.jira.access_model import Site
from brain.connectors.jira.connector import UNDOCUMENTED, JiraConnector, Undocumented, factory
from brain.core.connector_api import ItemRef, PermissionUnknown, Registry, Source
from brain.core.secret_refs import SecretReader
from brain.testing.fake_fetch import ReplayTransport

from .server import (
    FakeSite,
    auth,
    factory_connector,
    grant,
    issue,
    project,
    serve,
    source,
)

pytestmark = pytest.mark.anyio


def _touched(*_: object) -> str:
    raise AssertionError("the factory read something")


class _NoFetcher:
    def __getattribute__(self, name: str) -> object:
        raise AssertionError("the factory touched a fetcher")


def test_factory_is_cheap(monkeypatch: pytest.MonkeyPatch) -> None:
    """``factory`` reads no config, no secret and sends nothing; it registers nothing itself."""
    monkeypatch.setattr(SecretReader, "__call__", _touched, raising=False)
    monkeypatch.setattr(Source, "secret", _touched)
    monkeypatch.setattr(Source, "fetcher", _NoFetcher(), raising=False)
    built = factory()
    assert type(built) is JiraConnector
    tree = ast.parse(Path(module.__file__).read_text("utf-8"))
    body = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "factory")
    names = {n.id for n in ast.walk(body) if isinstance(n, ast.Name)}
    assert names == {"JiraConnector", "UNDOCUMENTED", "platform_clock", "Connector"}
    registry = Registry()
    registry.register("jira", factory)  # the registry's own checks of type and namespaces
    checked = registry.get("jira")()
    assert checked.connector_type == "jira"
    assert checked.principal_namespaces == frozenset({"jira"})


def test_factory_reads_are_undocumented() -> None:
    built = factory()
    assert isinstance(built, JiraConnector)
    assert built._reads is UNDOCUMENTED
    assert type(UNDOCUMENTED) is Undocumented


async def test_undocumented_reads_fail_closed() -> None:
    transport = ReplayTransport([])
    given = source(transport, "ALPHA")
    with pytest.raises(PermissionUnknown):
        await UNDOCUMENTED.level_grants(given, "10000", "10100")
    site = await UNDOCUMENTED.site(given)
    assert type(site) is Site
    assert site.anonymous is None
    assert transport.asked == []


async def test_factory_connector_never_public() -> None:
    """With the factory's reads an ``anyone`` grant gives exactly the authenticated principal."""
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000")],
        grants={"10000": [grant({"type": "anyone"})]},
    )
    transport = serve(site)
    given = source(transport, "ALPHA")
    evidence = await factory_connector().permissions(given, ItemRef("20000", "ALPHA/ALPHA-1"))
    assert {p.value for p in evidence.principals} == {auth()}
