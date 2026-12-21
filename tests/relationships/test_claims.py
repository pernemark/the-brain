"""M09-2 criterion 3: claims are validated on construction."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.extraction.anchors import LineAnchor, SectionAnchor
from brain.relationships.claims import Claim, RevisionRef
from brain.relationships.errors import InvalidClaim

A = uuid4()


class Text(str):
    pass


class FakeUUID(UUID):
    pass


@dataclass(frozen=True)
class SubSection(SectionAnchor):
    pass


def make(**change: Any) -> Claim:
    args: dict[str, Any] = {
        "subject_asset_id": A,
        "predicate": "links_to",
        "object_key": "url:x",
        "object_asset_id": None,
        "anchor": LineAnchor(1, 2),
        "method": "link",
    }
    return Claim(**{**args, **change})


def test_a_valid_claim_and_an_inferred_one() -> None:
    assert make().score is None
    assert make(method="embedding", score=0.25).score == 0.25
    assert make(object_asset_id=uuid4(), qualifier="1.2").qualifier == "1.2"


@pytest.mark.parametrize(
    "change",
    [
        {"subject_asset_id": str(A)},
        {"subject_asset_id": FakeUUID(int=A.int)},
        {"predicate": "Links_to"},
        {"predicate": Text("links_to")},
        {"object_key": "url:"},
        {"object_key": Text("url:x")},
        {"object_asset_id": "x"},
        {"object_asset_id": FakeUUID(int=A.int)},
        {"anchor": "line=1"},
        {"anchor": SubSection((1,))},
        {"anchor": None},
        {"method": "Link"},
        {"method": Text("link")},
        {"method": "other"},
        {"qualifier": ""},
        {"qualifier": "  "},
        {"qualifier": "a\nb"},
        {"qualifier": "a\x00"},
        {"qualifier": "q" * 1025},
        {"qualifier": Text("q")},
        {"qualifier": 3},
        {"score": 0.5},
        {"score": 0.0},
        {"method": "embedding"},
        {"method": "embedding", "score": True},
        {"method": "embedding", "score": 1},
        {"method": "embedding", "score": math.nan},
        {"method": "embedding", "score": math.inf},
        {"method": "embedding", "score": -0.01},
        {"method": "embedding", "score": 1.01},
    ],
)
def test_invalid_fields_are_refused_with_fixed_text(change: dict[str, Any]) -> None:
    with pytest.raises(InvalidClaim) as info:
        make(**change)
    assert not any(
        str(value) in str(info.value) for value in change.values() if len(str(value)) > 3
    )


def test_a_float_subclass_score_is_refused() -> None:
    class Score(float):
        pass

    with pytest.raises(InvalidClaim):
        make(method="embedding", score=Score(0.5))


def test_the_bounds_of_score_and_qualifier_are_accepted() -> None:
    assert make(method="embedding", score=0.0).score == 0.0
    assert make(method="co_reference", score=1.0).score == 1.0
    assert make(qualifier="q" * 1024).qualifier is not None


def test_revision_ref_needs_two_uuids() -> None:
    assert RevisionRef(A, uuid4())
    for bad in [(str(A), uuid4()), (A, None), (FakeUUID(int=A.int), uuid4())]:
        with pytest.raises(InvalidClaim):
            RevisionRef(*bad)  # type: ignore[arg-type]
