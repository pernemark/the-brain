"""Confluence Cloud passes the connector contract kit, through its own factory (M06-16 criteria 1
and 4). Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.confluencecloud import connector as module
from brain.core.connector_api import (
    MAX_TITLE_BYTES,
    PUBLIC,
    CheckedConnector,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    Registry,
)
from brain.testing.connector_contract import run_contract
from brain.worker.connectors import CONNECTORS

from .kit_scenario import ACTIONS, World, scenario, unstated_items

pytestmark = pytest.mark.anyio


def test_the_registration() -> None:
    assert [entry for entry in CONNECTORS if entry[0] == "confluencecloud"] == [
        ("confluencecloud", module.factory)
    ]
    registry = Registry()
    for connector_type, factory in CONNECTORS:
        registry.register(connector_type, factory)
    built = registry.get("confluencecloud")()
    assert built.principal_namespaces == frozenset({"confluencecloud"})
    assert registry.get("confluence")().principal_namespaces == frozenset({"confluence"})
    assert module.factory() is not module.factory()  # nothing is kept between two jobs


async def test_kit(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    monkeypatch.setattr(module, "platform_clock", world.ticks)
    given = scenario(world)
    assert unstated_items(given) == []
    report = await run_contract(module.factory, given)
    assert report.steps == len(ACTIONS)
    assert report.fetched > 0
    assert report.evidence > 0
    assert report.too_large >= 1
    assert report.permission_unknown >= 1
    assert report.rate_limited == 4
    assert report.left_deleted == 0  # ``changes`` never says ``deleted``: reconcile observes it
    registry = Registry()
    registry.register("confluencecloud", module.factory)
    connector: CheckedConnector = registry.get("confluencecloud")()
    found = (await connector.discover(given.source)).discovery
    assert "13" not in {item.ref.external_id for item in found.items}
    with pytest.raises(ItemGone):
        await connector.fetch(given.source, ItemRef("13", "ENG/Third"))
    for item in found.items:
        evidence = await connector.permissions(given.source, item.ref)
        values = {principal.value for principal in evidence.principals}
        assert PUBLIC not in values
        assert all(value.startswith("confluencecloud:") for value in values)
    titles = {}
    for ident in ("14", "15", "16"):
        titles[ident] = (await connector.fetch(given.source, ItemRef(ident, "ENG/x"))).title
    assert titles["14"] == "nultitle"
    assert titles["15"] == "lone  surrogate"
    assert len((titles["16"] or "").encode()) == MAX_TITLE_BYTES
    with pytest.raises(ItemTooLarge):
        await connector.fetch(given.source, ItemRef("att31", "ENG/Second/large.bin"))
