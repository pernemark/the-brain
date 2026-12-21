"""The citation of one result (M10-2 criterion 2). Pure; synthetic values."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from brain.api.citation_policy import InvalidCitation, captured_text, cite
from brain.extraction.anchors import LineAnchor, PageAnchor, SectionAnchor, SheetAnchor, SlideAnchor

REV = UUID("00000000-0000-4000-8000-000000000001")
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
REV_LINK = "https://example.test/doc/rev-7"
ASSET_LINK = "https://example.test/doc"


def make(**changes: Any) -> Any:
    args: dict[str, Any] = {
        "revision_link": REV_LINK,
        "asset_link": ASSET_LINK,
        "source_revision": "v7",
        "revision_id": REV,
        "captured_at": WHEN,
        "anchor": None,
    }
    args.update(changes)
    return cite(**args)


def test_revision_link_wins_and_asset_link_is_the_fallback() -> None:
    assert make().link == REV_LINK
    assert make(revision_link=None).link == ASSET_LINK
    full = make()
    assert (full.revision, full.revision_id, full.captured_at, full.anchor) == (
        "v7",
        REV,
        WHEN,
        None,
    )


@pytest.mark.parametrize(
    "link",
    [
        "/relative",
        "file:///etc/hosts",
        "javascript:alert(1)",
        "https://user:pw@example.test/x",
        "https://example.test/a b",
        "https://example.test/a\x00b",
        "https://example.test:0443/x",
        "https://example.test/" + "a" * 2048,
        "",
        7,
    ],
)
def test_uncitable_links(link: object) -> None:
    assert make(revision_link=link, asset_link=link) is None
    assert make(revision_link=None, asset_link=None) is None


def test_a_failing_revision_link_is_not_replaced_by_the_asset_link() -> None:
    assert make(revision_link="javascript:x", asset_link=ASSET_LINK) is None


@pytest.mark.parametrize(
    ("anchor", "text"),
    [
        (PageAnchor(3, 4), "page=3-4"),
        (SlideAnchor(7, True), "slide=7/notes"),
        (SectionAnchor((2, 1, 3)), "section=2.1.3"),
        (LineAnchor(10, 24), "lines=10-24"),
        (SheetAnchor("S1", 1, 1, 20, 4), "sheet=S1!A1:D20"),
        (None, None),
    ],
)
def test_anchor_text(anchor: object, text: str | None) -> None:
    assert make(anchor=anchor).anchor == text


def test_time_is_cited_in_utc() -> None:
    local = datetime(2026, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    assert make(captured_at=local).captured_at == WHEN
    assert captured_text(local) == "2026-01-02T03:04:05.000000Z"
    assert captured_text(WHEN.replace(microsecond=120)) == "2026-01-02T03:04:05.000120Z"


class When(datetime):
    pass


class Str(str):
    pass


@pytest.mark.parametrize(
    "bad",
    [
        {"captured_at": datetime(2026, 1, 2)},
        {"captured_at": When(2026, 1, 2, tzinfo=UTC)},
        {"captured_at": "2026-01-02T00:00:00Z"},
        {"source_revision": ""},
        {"source_revision": "  "},
        {"source_revision": "v\x07"},
        {"source_revision": "v" * 1025},
        {"source_revision": Str("v1")},
        {"source_revision": 7},
        {"revision_id": str(REV)},
        {"anchor": "page=3"},
    ],
)
def test_invalid_inputs(bad: dict[str, Any]) -> None:
    with pytest.raises(InvalidCitation, match=r"^[a-z ]+$"):
        make(**bad)
