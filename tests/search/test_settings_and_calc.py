"""Settings, the mapping's pure parts, chunking and bulk bodies (M08-3 criteria 1, 4, 9)."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from brain.config import Settings
from brain.core.fetch_config import no_bool_number
from brain.extraction import text_calc
from brain.extraction.anchors import LineAnchor
from brain.extraction.document import Document, Element
from brain.search import bulk_calc, chunks_calc
from brain.search.bulk_calc import Action
from tests.search.support import lines


def test_defaults() -> None:
    settings = Settings()
    assert settings.search_url == "http://127.0.0.1:9200"
    assert settings.search_index == "brain-documents"
    assert settings.search_timeout_seconds == 30
    assert settings.search_index_replicas == 1
    assert no_bool_number(1) == 1


@pytest.mark.parametrize("url", ["https://search.example.test", "http://127.0.0.1:9200/"])
def test_accepted_urls(url: str) -> None:
    assert Settings(search_url=url).search_url == url.rstrip("/")


@pytest.mark.parametrize(
    "values",
    [
        {"search_url": "ftp://127.0.0.1"},
        {"search_url": "http://user:s3cr3t-pw@127.0.0.1"},
        {"search_url": "http://127.0.0.1?a=1"},
        {"search_url": "http://127.0.0.1?"},
        {"search_url": "http://127.0.0.1#f"},
        {"search_url": "http://127.0.0.1/path"},
        {"search_url": "http://127.0.0.1:port"},
        {"search_url": "http://"},
        {"search_index": "Brain"},
        {"search_index": "-x"},
        {"search_index": "a_b"},
        {"search_index": "a" * 64},
        {"search_timeout_seconds": 0},
        {"search_timeout_seconds": 301},
        {"search_timeout_seconds": True},
        {"search_index_replicas": True},
        {"search_index_replicas": -1},
        {"search_index_replicas": 6},
    ],
)
def test_refused_settings(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(**values)  # type: ignore[arg-type]
    assert "s3cr3t-pw" not in str(caught.value)


def test_split_keeps_every_character() -> None:
    text = "alpha beta gammadeltaepsilon zeta"
    pieces = list(text_calc.split_text(text, 8))
    assert "".join(pieces) == text
    assert all(len(piece) <= 8 for piece in pieces)
    assert pieces[:3] == ["alpha ", "beta ", "gammadel"]
    assert list(text_calc.split_text("ab\U0001f600cd", 3)) == ["ab\U0001f600", "cd"]
    assert list(text_calc.split_text("ab\ud800\udc00cd", 3)) == ["ab", "\ud800\udc00c", "d"]


def test_long_element_pieces_keep_the_anchor_and_do_not_share_a_chunk() -> None:
    found, cut = chunks_calc.chunk_document(
        lines("aa", "bbbb cccc dd", "e"), limit=10, max_chunks=100
    )
    assert not cut
    assert [(c.body, c.anchors) for c in found] == [
        ("aa", ("lines=1",)),
        ("bbbb cccc ", ("lines=2",)),
        ("dd\n\ne", ("lines=2", "lines=3")),
    ]


def test_anchor_bound_keeps_the_end_of_the_range() -> None:
    found, _ = chunks_calc.chunk_document(lines(*["x"] * 300), limit=4000, max_chunks=10)
    assert len(found) == 1
    assert len(found[0].anchors) == chunks_calc.MAX_ANCHORS
    assert found[0].anchors[-2:] == ("lines=255", "lines=300")


def test_headings_are_carried_into_later_chunks() -> None:
    elements = (
        Element("heading", LineAnchor(1, 1), None, "Intro", level=1),
        Element("text", LineAnchor(2, 2), None, "aaaaaaaa"),
        Element("heading", LineAnchor(3, 3), None, "Next", level=1),
        Element("text", LineAnchor(4, 4), None, "bbbbbbbb"),
    )
    found, _ = chunks_calc.chunk_document(Document("lines", elements), limit=10, max_chunks=10)
    assert [c.headings for c in found] == [("Intro",), ("Intro",), ("Intro", "Next"), ("Next",)]


def test_bulk_bodies_are_bounded_and_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    asset = UUID(int=1)
    actions = [
        Action("index", bulk_calc.doc_id(asset, n), {"b": "é", "a": n}, 7) for n in range(1001)
    ]
    made = list(bulk_calc.batches("i", actions))
    assert [len(held) for held, _ in made] == [500, 500, 1]
    assert made[2][1] == (
        b'{"index":{"_id":"00000000-0000-0000-0000-000000000001:1000","_index":"i",'
        b'"version":7,"version_type":"external"}}\n'
        b'{"a":1000,"b":"\xc3\xa9"}\n'
    )
    monkeypatch.setattr(bulk_calc, "MAX_BYTES", 300)
    sizes = [(len(held), len(body)) for held, body in bulk_calc.batches("i", actions[:5])]
    assert len(sizes) > 1
    assert all(size <= 300 for _, size in sizes)
    monkeypatch.setattr(bulk_calc, "MAX_BYTES", 1)
    assert [len(held) for held, _ in bulk_calc.batches("i", actions[:3])] == [1, 1, 1]
