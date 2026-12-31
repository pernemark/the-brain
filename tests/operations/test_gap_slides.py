"""A deck with a slide without text in the gap report, by the command, the console and MCP (M07-19
criterion 7). Real PostgreSQL, synthetic data."""

from __future__ import annotations

from typing import Any

import pytest

from brain.extraction import Document, ExtractionResult, PartFailure, SlideAnchor, docling_wire
from tests.operations.console_support import add
from tests.operations.fact_support import Catalog, Commands, same
from tests.operations.mcp_support import identities, serving
from tests.operations.onboard_support import Desk
from tests.operations.support import AConn

pytestmark = pytest.mark.anyio


def counted(*slides: int) -> int | None:
    """What the record of a deck says whose ``slides`` gave no text."""
    failures = tuple(PartFailure(SlideAnchor(n, False), "no_text") for n in slides)
    result = ExtractionResult(
        "0" * 64, docling_wire.PPTX, "docling", "1", Document("slides", (), failures)
    )
    return result.pages_without_text


def textless(found: dict[str, Any]) -> list[int]:
    return [
        gap["items"]
        for source in found["sources"]
        for collection in source["collections"]
        for gap in collection["gaps"]
        if gap["kind"] == "pages_without_text"
    ]


async def test_a_deck_counts_once_and_one_without_a_count_not_at_all(
    db_url: str, aconn: AConn, desk: Desk
) -> None:
    catalog = Catalog(aconn)
    await identities(aconn)
    source = await add(aconn, "decks")
    await catalog.item(source, pages=counted(2, 3))  # two slides, one document
    await catalog.item(source, pages=counted())  # every slide gave text
    await catalog.item(source, pages=None)  # a record from before
    assert (counted(2, 3), counted()) == (2, 0)
    async with serving(db_url) as server:
        whole = await same(server, "list_gaps")
    assert textless(whole) == [1]
    assert textless(await Commands(desk).gaps()) == [1]
