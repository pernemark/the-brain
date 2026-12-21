"""A connector reads through ``source.fetcher`` under the real engine (M04-1 criterion 17).

Real PostgreSQL (``BRAIN_TEST_*``), the fake connector and store. The engine's fetcher factory
(``engine_source.fetcher_factory``, the one injection point) is replaced by ``replay_fetcher``.
One of three items redirects to an internal address: its ``fetch`` raises ``FetchRefused``, the
run records it as a failed item by class name, and the other two are stored. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core import engine_source
from brain.core.connector_api import FetchedItem, Fetcher, ItemRef, Source
from brain.testing.fake_fetch import Exchange, ReplayTransport, replay_fetcher
from tests.core.engine_support import HookedConnector, Rig, make_rig

pytestmark = pytest.mark.anyio

BASE = "https://items.test/items"
LEAK = "LEAK-CANARY-SCENARIO"


class FetchingConnector(HookedConnector):
    """The fake connector, reading each item's content over the source's fetcher."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        response = await source.fetcher.get(
            f"{BASE}/{item_ref.external_id}", accept=("text/plain",)
        )
        return replace(item, content=response.content, canonical_url=response.url)


@pytest.fixture
async def fetching_rig(
    engine_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Rig, ReplayTransport, list[UUID]]]:
    plain = (("Content-Type", "text/plain"),)
    transport = ReplayTransport(
        [
            Exchange("GET", f"{BASE}/a", 200, plain, b"one", times=5),
            Exchange("GET", f"{BASE}/b", 302, (("Location", f"http://10.0.0.1/{LEAK}"),), times=5),
            Exchange("GET", f"{BASE}/c", 200, plain, b"three", times=5),
        ]
    )
    built: list[UUID] = []

    def factory(settings: Settings, source_id: UUID) -> Fetcher:
        built.append(source_id)
        return replay_fetcher(transport, source_id=source_id)

    monkeypatch.setattr(engine_source, "fetcher_factory", factory)
    async with make_rig(engine_url, connector_cls=FetchingConnector) as made:
        yield made, transport, built


async def test_three_items_one_refused(
    fetching_rig: tuple[Rig, ReplayTransport, list[UUID]],
) -> None:
    rig, transport, built = fetching_rig
    rig.add("a", b"one")
    rig.add("b", b"two")
    rig.add("c", b"three")
    await rig.sync()
    assert built
    assert set(built) == {rig.source_id}
    assert [r[1:] for r in await rig.revisions("b")] == [("failed", "FetchRefused")]
    assert (await rig.current_revision("a"))[1] == "fetched"
    assert (await rig.current_revision("c"))[1] == "fetched"
    stored = await rig.rows(
        "SELECT a.external_id, r.canonical_url FROM assets a "
        "JOIN asset_revisions r ON r.id = a.current_revision_id "
        "WHERE a.source_id = %s AND r.crawl_status = 'fetched' "
        "ORDER BY a.external_id",
        rig.source_id,
    )
    assert stored == [("a", f"{BASE}/a"), ("c", f"{BASE}/c")]
    assert f"{BASE}/b" in transport.urls_asked()
    assert not any("10.0.0.1" in url for url in transport.urls_asked())
    for table in ("asset_revisions", "sync_runs", "jobs"):
        assert LEAK not in repr(await rig.rows(f"SELECT * FROM {table}"))
