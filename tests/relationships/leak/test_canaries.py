"""M09-11 criterion 1: the canaries of the SYNTHETIC graph corpus.

Every canary has the four properties of decision 3; the control ctl1 finds each one, no output
of a subject that may not see it holds one, and ctl2 finds none of the removed part.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest

from tests.relationships.leak.cases import ROLES, build_case
from tests.relationships.leak.graph_corpus import (
    canary,
    canary_problems,
    full_text,
    id_forms,
    issued,
    new_canary,
)
from tests.relationships.leak.oracle import differential
from tests.relationships.support import AConn

ROLE_WORDS = ("title", "path", "key", "qual")


def test_the_canary_helper_has_the_four_properties() -> None:
    made = [canary(role, n) for role in ROLE_WORDS for n in (*range(1, 1200), 999_999)]
    assert canary_problems(made) == []


def test_no_canary_fits_a_uuid_a_digest_a_number_or_a_timestamp() -> None:
    sample = canary("key", 7)
    assert re.fullmatch(r"[0-9a-fA-F-]+", sample) is None
    assert re.fullmatch(r"[0-9T:+.\- Z]+", sample) is None
    assert all(sample not in form for form in id_forms(uuid4()))


def test_the_property_check_rejects_a_short_numeric_marker() -> None:
    # The flaky 4-digit marker of an earlier suite breaks the first two rules.
    assert canary_problems(["4711"]) != []
    assert canary_problems(["RelLeakQZ-x", "RelLeakQZ-x"]) != []
    one = new_canary("key")
    assert canary_problems([one, f"{one}-QZmore"]) != []


@pytest.mark.anyio
async def test_every_canary_the_corpus_makes(aconn: AConn) -> None:
    for role in ROLES:
        condition = "rejected" if role == "rejected_only" else "unknown"
        for hop in (1, 2, 3):
            case = await build_case(aconn, role, condition, hop)
            assert case.graph.part.all_canaries()
    made = issued()
    assert len(made) > 100
    assert canary_problems(list(made)) == []


@pytest.mark.anyio
@pytest.mark.parametrize("role", ROLES)
async def test_controls_find_each_canary_and_outputs_none(aconn: AConn, role: str) -> None:
    condition = "rejected" if role == "rejected_only" else "revoked"
    case = await build_case(aconn, role, condition, 1)
    outputs = await differential(case)
    canaries = case.graph.part.all_canaries()
    assert all(value in full_text(outputs.ctl1) for value in canaries)  # every hop is <= 2
    for output in (outputs.out1, outputs.out2, outputs.ctl2):
        assert [value for value in canaries if value in full_text(output)] == []
