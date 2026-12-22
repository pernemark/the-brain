"""M09-9: the pure rules (criterion 8 and the parts of 2 and 3 that need no database)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.relationships import inference_calc as calc
from brain.relationships.errors import InvalidClaim


class _Sub(UUID):
    pass


def test_asset_key_is_canonical() -> None:
    value = uuid4()
    assert calc.asset_key(value) == f"asset:{value}"


@pytest.mark.parametrize("value", [str(uuid4()), _Sub(str(uuid4())), None])
def test_asset_key_refuses_anything_but_a_uuid(value: object) -> None:
    with pytest.raises(InvalidClaim):
        calc.asset_key(value)  # type: ignore[arg-type]


def test_only_canonical_asset_targets_name_ids() -> None:
    value = uuid4()
    targets = [f"asset:{value}", f"asset:{value.hex}", "asset:x", f"url:{value}"]
    assert calc.asset_ids_of(targets) == [value]


def test_vectors_are_little_endian_float32() -> None:
    assert calc.pack((1.0, -2.0)) == b"\x00\x00\x80\x3f\x00\x00\x00\xc0"
    assert calc.unpack(calc.pack((0.5, 0.25))) == (0.5, 0.25)


def test_cosine_is_clamped() -> None:
    assert calc.cosine((1.0, 0.0), (-1.0, 0.0)) == 0.0
    assert calc.cosine((1.0001, 0.0), (1.0, 0.0)) == 1.0
    assert calc.cosine((0.6, 0.8), (0.8, 0.6)) == pytest.approx(0.96)


def test_top_k_keeps_the_best_then_the_lowest_ids() -> None:
    ids = sorted(uuid4() for _ in range(4))
    top = calc.TopK(3)
    for asset_id, score in zip(reversed(ids), (0.5, 0.5, 0.5, 0.9), strict=True):
        top.add(score, asset_id)
    assert top.ranked() == [(ids[0], 0.9), (ids[1], 0.5), (ids[2], 0.5)]


def test_rank_co_reference_needs_two_shared_targets_and_the_minimum() -> None:
    near, one, weak = uuid4(), uuid4(), uuid4()
    mine = {"a", "b", "c", "d"}
    others = {
        near: {"a", "b", "c"},
        one: {"a"},
        weak: {"a", "b", *(f"w{n}" for n in range(20))},
    }
    ranked = calc.rank_co_reference(mine, others, minimum=0.2, shared=2, limit=20)
    assert ranked == [(near, 0.75)]
