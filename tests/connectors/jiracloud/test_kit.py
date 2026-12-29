"""Jira Cloud passes the connector contract kit, through its own factory (M06-13 criteria 1 and 4).
Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.jiracloud import connector as module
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

from .kit_scenario import ACTIONS, World, missing_comments, scenario
from .site import values

pytestmark = pytest.mark.anyio


def test_the_registration() -> None:
    assert [entry for entry in CONNECTORS if entry[0] == "jiracloud"] == [
        ("jiracloud", module.factory)
    ]
    registry = Registry()
    for connector_type, factory in CONNECTORS:
        registry.register(connector_type, factory)
    built = registry.get("jiracloud")()
    assert built.principal_namespaces == frozenset({"jiracloud"})
    assert registry.get("jira")().principal_namespaces == frozenset({"jira"})
    assert module.factory() is not module.factory()  # nothing is kept between two jobs


async def test_kit(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    monkeypatch.setattr(module, "platform_clock", world.ticks)
    given = scenario(world)
    assert missing_comments(given) == []
    report = await run_contract(module.factory, given)
    assert report.steps == len(ACTIONS)
    assert report.fetched > 0
    assert report.evidence > 0
    assert report.too_large >= 1
    assert report.permission_unknown >= 1
    assert report.rate_limited == 4
    assert report.left_deleted == 0  # ``changes`` never says ``deleted``: reconcile observes it
    registry = Registry()
    registry.register("jiracloud", module.factory)
    connector: CheckedConnector = registry.get("jiracloud")()
    found = (await connector.discover(given.source)).discovery
    listed = {item.ref.external_id for item in found.items}
    assert not listed & {"20003", "comment:30003"}
    with pytest.raises(ItemGone):
        await connector.fetch(given.source, ItemRef("20003", "ALPHA/ALPHA-3"))
    for item in found.items:
        evidence = await connector.permissions(given.source, item.ref)
        assert PUBLIC not in values(evidence)
        assert all(value.startswith("jiracloud:") for value in values(evidence))
    titles = {}
    for ident in ("20011", "20012", "20013"):
        titles[ident] = (await connector.fetch(given.source, ItemRef(ident, "ALPHA/x"))).title
    assert titles["20011"] == "ALPHA-11 nulsummary"
    assert titles["20012"] == "ALPHA-12 lone  surrogate"
    assert len((titles["20013"] or "").encode()) == MAX_TITLE_BYTES
    with pytest.raises(ItemTooLarge):
        await connector.fetch(given.source, ItemRef("20010", "ALPHA/ALPHA-10"))
