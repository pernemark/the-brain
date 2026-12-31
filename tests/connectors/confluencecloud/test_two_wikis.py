"""One deployment with a Confluence source and a Confluence Cloud source: no principal of one opens
an item of the other (M06-16 criterion 4). Synthetic.

Both sources are synced into one database through the real handlers, and each decision is asked of
``brain.permissions`` with a scope that holds the item's own source, so that only the principals
refuse.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import engine_source
from tests.connectors.confluence import engine_support as hosted

from . import engine_support as cloud

pytestmark = pytest.mark.anyio


async def _principals(rig: hosted.SiteRig | cloud.SiteRig) -> dict[str, list[str]]:
    """The principals of every live asset's current evidence, by external id."""
    rows = await rig.rows(
        "SELECT a.external_id, e.principals FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.deleted_at IS NULL",
        rig.source_id,
    )
    return {row[0]: list(row[1]) for row in rows}


async def test_no_principal_of_one_opens_an_item_of_the_other(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("hosted", "cloud"):
        (tmp_path / name).mkdir()
    fetchers: dict[UUID, Callable[..., Any]] = {}
    async with hosted.site_rig(engine_url, tmp_path / "hosted", monkeypatch) as confluence:
        fetchers[confluence.source_id] = engine_source.fetcher_factory
        async with cloud.site_rig(engine_url, tmp_path / "cloud", monkeypatch) as wiki:
            fetchers[wiki.source_id] = engine_source.fetcher_factory
            monkeypatch.setattr(
                engine_source,
                "fetcher_factory",
                lambda settings, source_id: fetchers[source_id](settings, source_id),
            )
            rigs: tuple[hosted.SiteRig | cloud.SiteRig, ...] = (confluence, wiki)
            for rig in rigs:
                await rig.sync()
                await rig.reconcile()
            held = [await _principals(rig) for rig in rigs]
            namespaces = ("confluence:", "confluencecloud:")
            for mine, other in ((0, 1), (1, 0)):
                everything = sorted({p for found in held[mine].values() for p in found})
                assert everything
                assert all(p.startswith(namespaces[mine]) for p in everything)
                own = [i for i in held[mine] if await rigs[mine].visible(i, *everything)]
                assert own
                assert held[other]
                for item in held[other]:
                    assert not await rigs[other].visible(item, *everything)
