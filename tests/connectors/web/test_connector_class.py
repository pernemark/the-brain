"""Criterion 2 of M04-4: the ``WebConnector`` class, seen directly and through a ``Registry``.

Every host is under ``.test`` and every page is synthetic.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.connectors.web.config_policy import WebConfigError
from brain.connectors.web.connector import WebConnector
from brain.core import connector_api
from brain.testing import connector_contract_values as values

from .crawl_support import SITE, Web, html, redirect, status, web

pytestmark = pytest.mark.anyio


def site() -> Web:
    return web(
        {
            f"{SITE}/": html("/a", "/gone", "/moved", title="Home"),
            f"{SITE}/a": html(title="A"),
            f"{SITE}/gone": status(404),
            f"{SITE}/moved": redirect("/a"),
        }
    )


def checked(w: Web) -> connector_api.CheckedConnector:
    registry = connector_api.Registry()
    registry.register("web", w.connector)
    return registry.get("web")()


def ref(external_id: str, revision: str | None = None) -> connector_api.ItemRef:
    return connector_api.ItemRef(external_id, "p", source_revision=revision)


async def test_built_without_arguments_and_without_io() -> None:
    connector = WebConnector()
    assert connector.connector_type == "web"
    assert type(connector.connector_type) is str
    assert connector.principal_namespaces == frozenset()
    assert type(connector.principal_namespaces) is frozenset
    for name, parameter in inspect.signature(WebConnector).parameters.items():
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name
        assert parameter.default is not inspect.Parameter.empty, name


async def test_building_sends_nothing() -> None:
    w = site()
    w.connector()
    checked(w)
    assert w.asked() == []


@pytest.mark.parametrize("method", ["changes", "discover", "fetch", "permissions"])
@pytest.mark.parametrize(
    "config",
    [
        {"unknown_key": 1},
        {"batch_pages": 0},
        {"seeds": []},
        {"min_delay_seconds": -1},
    ],
    ids=["unknown", "batch", "seeds", "delay"],
)
async def test_each_method_parses_the_configuration_first(
    method: str, config: dict[str, Any]
) -> None:
    w = web({f"{SITE}/": html(title="Home")}, config)
    connector = w.connector()
    calls: dict[str, Callable[[], Awaitable[object]]] = {
        "changes": lambda: connector.changes(w.source, None),
        "discover": lambda: connector.discover(w.source),
        "fetch": lambda: connector.fetch(w.source, ref(f"{SITE}/")),
        "permissions": lambda: connector.permissions(w.source, ref(f"{SITE}/")),
    }
    with pytest.raises(WebConfigError):
        await calls[method]()
    assert w.asked() == []


async def test_the_registry_accepts_every_result() -> None:
    """The ``CheckedConnector`` re-checks every result against the contract."""
    w = site()
    connector = checked(w)
    checkpoint = None
    while True:
        batch = await connector.changes(w.source, checkpoint)
        checkpoint = batch.next_checkpoint
        if batch.complete:
            break
    discovery = await connector.discover(w.source)
    assert {item.ref.external_id for item in discovery.items} == {f"{SITE}/", f"{SITE}/a"}
    for item in discovery.items:
        assert (await connector.fetch(w.source, item.ref)).ref.external_id == item.ref.external_id
        evidence = await connector.permissions(w.source, item.ref)
        assert {p.value for p in evidence.principals} == {connector_api.PUBLIC}


async def test_every_value_passes_the_kit_value_rules() -> None:
    """``value-type`` and ``text-value`` of ``connector_contract_values`` on what it returns."""
    w = site()
    connector = w.connector()
    checkpoint = None
    seen: list[connector_api.Change] = []
    while True:
        batch = await connector.changes(w.source, checkpoint)
        changes, checkpoint, complete = values.change_batch(batch)
        values.batch_text(changes, checkpoint)
        seen += changes
        if complete:
            break
    assert {c.kind for c in seen} == {"added", "deleted"}
    discovery = await connector.discover(w.source)
    values.discovery(discovery)
    values.discovery_text(discovery)
    for item in discovery.items:
        fetched = await connector.fetch(w.source, item.ref)
        values.fetched(fetched)
        values.fetched_text(fetched)
        evidence = await connector.permissions(w.source, item.ref)
        assert {p.value for p in evidence.principals} == {connector_api.PUBLIC}


async def test_errors_through_the_registry_keep_their_type() -> None:
    w = site()
    connector = checked(w)
    with pytest.raises(connector_api.ItemGone):
        await connector.fetch(w.source, ref(f"{SITE}/gone"))
    with pytest.raises(connector_api.ItemGone):
        await connector.permissions(w.source, ref(f"{SITE}/moved"))
    with pytest.raises(connector_api.PermissionUnknown):
        await connector.permissions(w.source, ref("https://far.test/x"))
