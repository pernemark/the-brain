"""Attack cases (M03-2 criterion 8; amendments M02-8 1 and M02-9 3), on real PostgreSQL.

Write-path cases: values the principal grammar refuses (a trailing space, a non-NFC form) can never
be stored, so nothing can be compared against them. They are kept apart from the ``no_grant``
cases, which use only forms the grammar stores as different ids (case, fullwidth and other
compatibility forms). Nothing in ``brain.permissions`` normalises a principal. Synthetic values.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from brain.core.catalog.errors import InvalidInput
from brain.permissions import evaluator
from tests.permissions.support import (
    FRESHNESS,
    grant,
    new_asset,
    new_source,
    read_facts,
    scope,
    user,
)

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]


# --- write path: refused values are never stored ----------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "github:team/x ",  # trailing space
        " github:team/x",
        "github:team/x\u200b",  # zero-width space
        "github:team/e\u0301",  # NFD: not in NFC
        "github:team/\u212b",  # angstrom sign: NFC turns it into another code point
        "user:id/x",  # reserved namespace
    ],
    ids=["trailing-space", "leading-space", "zero-width", "nfd", "non-nfc-singleton", "reserved"],
)
async def test_refused_principal_is_never_stored(aconn: AConn, value: str) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    current = await grant(aconn, asset, ["github:team/other"])
    with pytest.raises(InvalidInput):
        await grant(aconn, asset, [value])
    facts = await read_facts(aconn, asset)
    assert facts.evidence_id == current
    assert facts.principals == ("github:team/other",)


# --- no_grant: storable look-alikes -----------------------------------------------------------


@pytest.mark.parametrize(
    "stored",
    [
        "github:team/X",  # case
        "github:team/\uff58",  # fullwidth x
        "github:team/\u24e7",  # circled x, a compatibility form
        "github:team/x\u0301",  # x with combining acute (already NFC, a different id)
        "github:team/xx",
    ],
    ids=["case", "fullwidth", "circled", "combining", "longer"],
)
async def test_look_alike_evidence_gives_no_grant(aconn: AConn, stored: str) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    await grant(aconn, asset, [stored])
    holder = user("alice", "github:team/x")
    got = await evaluator.decide(aconn, holder, scope(source), asset, freshness=FRESHNESS)
    assert got.reason == "no_grant"


async def test_subject_holding_the_look_alike_does_not_match_the_original(aconn: AConn) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    await grant(aconn, asset, ["github:team/x"])
    for held in ("github:team/X", "github:team/\uff58", "github:team/x\u0301"):
        got = await evaluator.decide(
            aconn, user("alice", held), scope(source), asset, freshness=FRESHNESS
        )
        assert got.reason == "no_grant", held


async def test_public_with_status_unknown_is_invisible(aconn: AConn) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    await grant(aconn, asset, ["public"])
    await grant(aconn, asset, [], status="unknown")
    got = await evaluator.decide(aconn, user("alice"), scope(source), asset, freshness=FRESHNESS)
    assert got.reason == "evidence_unknown"
    # `unknown` evidence cannot carry principals at all.
    with pytest.raises(InvalidInput):
        await grant(aconn, asset, ["public"], status="unknown")


async def test_public_asset_from_a_source_outside_scope_is_invisible(aconn: AConn) -> None:
    inside = await new_source(aconn)
    outside = await new_source(aconn)
    asset = await new_asset(aconn, outside)
    await grant(aconn, asset, ["public"])
    got = await evaluator.decide(aconn, user("alice"), scope(inside), asset, freshness=FRESHNESS)
    assert got.reason == "out_of_scope"
    shown = await evaluator.visible(
        aconn, user("alice"), scope(inside), [asset], freshness=FRESHNESS
    )
    assert shown == set()
