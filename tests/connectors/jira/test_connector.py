"""The connector class and its factory (M06-6 criterion 1, decisions 2 and 13). Synthetic."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import brain.connectors.jira.connector as module
from brain.connectors.jira.access_model import Site
from brain.connectors.jira.connector import UNDOCUMENTED, JiraConnector, Undocumented, create
from brain.core.connector_api import ItemRef, PermissionUnknown, Registry
from brain.testing.fake_fetch import ReplayTransport

from .server import (
    FakeSite,
    auth,
    factory,
    grant,
    issue,
    project,
    serve,
    source,
)

pytestmark = pytest.mark.anyio


def test_factory_is_cheap() -> None:
    """``create`` reads no config, no secret and sends nothing; it registers nothing."""
    built = create()
    assert type(built) is JiraConnector
    assert built.connector_type == "jira"
    assert built.principal_namespaces == frozenset({"jira"})
    tree = ast.parse(Path(module.__file__).read_text("utf-8"))
    factory = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "create")
    names = {n.id for n in ast.walk(factory) if isinstance(n, ast.Name)}
    assert names == {"JiraConnector", "UNDOCUMENTED", "platform_clock", "Connector"}
    registry = Registry()
    registry.register("jira", create)  # the registry's own checks of type and namespaces
    assert registry.get("jira")().connector_type == "jira"


def test_factory_reads_are_undocumented() -> None:
    built = create()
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
    evidence = await factory().permissions(given, ItemRef("20000", "ALPHA/ALPHA-1"))
    assert {p.value for p in evidence.principals} == {auth()}
