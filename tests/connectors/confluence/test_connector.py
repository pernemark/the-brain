"""The connector class and its factory (M06-2 criterion 1, decisions 2 and 13). Synthetic."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import brain.connectors.confluence.connector as module
from brain.connectors.confluence.connector import (
    UNDOCUMENTED,
    ConfluenceConnector,
    Undocumented,
)
from brain.connectors.confluence.connector import factory as connector_factory
from brain.connectors.confluence.space_reads import DocumentedReads
from brain.core.connector_api import ItemRef, PermissionUnknown, Registry
from brain.testing.fake_fetch import ReplayTransport

from .server import basic_site, factory, serve, source

pytestmark = pytest.mark.anyio


def _refuse(name: str) -> str:
    raise AssertionError("the factory read a secret")


def test_factory_is_cheap() -> None:
    """``factory`` reads no config, no secret and sends nothing; registering it in a fresh
    registry names the type and exactly its namespace."""
    transport = ReplayTransport([])
    source(transport, "ALPHA", secret=_refuse, raw={"anything": "x"})
    built = connector_factory()
    assert type(built) is ConfluenceConnector
    assert built.connector_type == "confluence"
    assert built.principal_namespaces == frozenset({"confluence"})
    tree = ast.parse(Path(module.__file__).read_text("utf-8"))
    found = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "factory")
    names = {n.id for n in ast.walk(found) if isinstance(n, ast.Name)}
    assert names == {
        "ConfluenceConnector",
        "DocumentedReads",
        "UNDOCUMENTED",
        "platform_clock",
        "Connector",
    }
    registry = Registry()
    registry.register("confluence", connector_factory)
    checked = registry.get("confluence")()
    assert checked.connector_type == "confluence"
    assert checked.principal_namespaces == frozenset({"confluence"})
    assert registry.types() == frozenset({"confluence"})
    assert module.CONNECTOR_TYPE == "confluence"
    assert transport.asked == []


def test_factory_reads_are_the_documented_ones() -> None:
    built = connector_factory()
    assert isinstance(built, ConfluenceConnector)
    assert type(built._reads) is DocumentedReads
    assert built._reads._states is UNDOCUMENTED
    assert type(UNDOCUMENTED) is Undocumented


async def test_no_user_has_a_state() -> None:
    transport = ReplayTransport([])
    given = source(transport, "ALPHA")
    assert tuple(await UNDOCUMENTED.user_states(given, ["u1"])) == ()
    assert transport.asked == []


async def test_factory_connector_hides_everything() -> None:
    transport = serve(basic_site())
    given = source(transport, "ALPHA")
    for ident, path in (("1001", "ALPHA/x"), ("1003", "ALPHA/y"), ("att2001", "ALPHA/z")):
        with pytest.raises(PermissionUnknown):
            await factory().permissions(given, ItemRef(ident, path))
