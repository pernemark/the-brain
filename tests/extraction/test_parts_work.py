"""M07-13 decision 5, "as today": the slices of the text parts are taken and the piece is cut where
the caller's ``work`` runs them, not on the event loop (from the Architect review of PR #681).
Real PostgreSQL and the fake store. All content is synthetic."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from brain.extraction import parts_calc, parts_excerpt
from brain.extraction.anchors import Anchor, PageAnchor
from brain.extraction.document import Document, Element
from brain.extraction.excerpt_calc import Excerpt, excerpt_at
from brain.extraction.parts_place_calc import Place, Slice, slices_of
from brain.extraction.slices import off_loop
from brain.extraction.text_calc import split_text
from tests.extraction.job_support import World
from tests.extraction.parts_support import make, read, stored

pytestmark = pytest.mark.anyio

# Every second element is on page 1, so the place is many slices of several text parts.
SCATTERED = Document(
    "paged",
    tuple(Element("text", PageAnchor(1 + n % 2, 1 + n % 2), None, f"e{n}") for n in range(40)),
)


@pytest.mark.parametrize("anchor", [PageAnchor(1, 1), None], ids=["scattered", "whole"])
async def test_slicing_and_cutting_run_in_work(
    world: World, monkeypatch: pytest.MonkeyPatch, anchor: Anchor | None
) -> None:
    monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 0)
    monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", 30)
    made = await stored(world, SCATTERED)
    await make(world, made.source)
    inside = [False]
    seen: dict[str, list[bool]] = {"slice": [], "cut": []}

    def slicing(place: Place, size: int, most: int) -> Iterator[Slice]:
        for one in slices_of(place, size, most):
            seen["slice"].append(inside[0])
            yield one

    def cutting(text: str, size: int) -> Iterator[str]:
        seen["cut"].append(inside[0])
        return iter(split_text(text, size))

    async def work(function: Callable[[Any], Any], value: Any) -> Any:
        def run(given: Any) -> Any:
            inside[0] = True
            try:
                return function(given)
            finally:
                inside[0] = False

        return await off_loop(run, value)

    monkeypatch.setattr(parts_excerpt, "slices_of", slicing)
    monkeypatch.setattr(parts_excerpt, "split_text", cutting)
    got = await read(world, made.record, anchor, limit=60, work=work)
    assert isinstance(got, Excerpt)
    assert got == excerpt_at(SCATTERED, anchor, limit=60)
    assert seen["cut"] == [True]
    if anchor is not None:
        assert len(seen["slice"]) > 10
        assert all(seen["slice"])
