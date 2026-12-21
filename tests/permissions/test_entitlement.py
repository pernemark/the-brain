"""Entitlements from the catalog (M03-2 criterion 3; amendments M02-9 1, 2), real PostgreSQL.

A service's sources are its stored set intersected with the sources enabled now; principals come
from ``Subject``, so a grant to a caller's own platform principal is honoured. Synthetic data only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import service_identities as si
from brain.core.identity import DirectoryIdentity, map_principals
from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.scope_policy import EMPTY_ENTITLEMENT, intersect
from brain.testing.fake_identity import FakeMappingProvider
from tests.permissions.support import (
    FRESHNESS,
    grant,
    new_asset,
    new_source,
    raw_grant,
    set_enabled,
    user,
)

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]


def fresh_name() -> str:
    return "svc-" + uuid4().hex[:20]


async def test_enabled_source_ids(aconn: AConn) -> None:
    on = await new_source(aconn)
    off = await new_source(aconn, enabled=False)
    gone = await new_source(aconn)
    await aconn.execute("DELETE FROM sources WHERE id = %s", (gone,))
    enabled = await evaluator.enabled_source_ids(aconn)
    assert on in enabled
    assert off not in enabled
    assert gone not in enabled


async def test_service_entitlement_drops_disabled_and_deleted_sources(aconn: AConn) -> None:
    a, b, c = [await new_source(aconn) for _ in range(3)]
    name = fresh_name()
    await si.upsert(aconn, name)
    await si.set_sources(aconn, name, [a, b, c])
    loaded = await si.load(aconn, name)
    assert loaded.sources == {a, b, c}
    await set_enabled(aconn, b, False)
    await aconn.execute("DELETE FROM sources WHERE id = %s", (c,))  # C is deleted after loading

    entitlement = await evaluator.service_entitlement(aconn, loaded)
    assert entitlement.sources == {a}
    assert entitlement.principals == loaded.subject().principals

    never: UUID = uuid4()
    assert intersect(None, entitlement).sources == {a}
    assert intersect(None, entitlement).narrowed is False
    only_b = intersect({b}, entitlement)
    assert only_b.sources == frozenset()
    assert only_b.narrowed is True
    assert only_b == intersect({never}, entitlement) == intersect({c}, entitlement)
    a_and_b = intersect({a, b}, entitlement)
    assert a_and_b.sources == {a}
    assert a_and_b.narrowed is True
    assert a_and_b == intersect({a, never}, entitlement)

    # Loaded again after the changes: the stored set no longer holds C; B is still dropped.
    again = await evaluator.service_entitlement(aconn, await si.load(aconn, name))
    assert again.sources == {a}


async def test_service_with_no_stored_sources_is_entitled_to_none(aconn: AConn) -> None:
    await new_source(aconn)
    name = fresh_name()
    await si.upsert(aconn, name)
    entitlement = await evaluator.service_entitlement(aconn, await si.load(aconn, name))
    assert entitlement.sources == frozenset()
    assert intersect(None, entitlement).sources == frozenset()


async def test_user_entitlement_is_the_enabled_sources_and_mapped_principals(aconn: AConn) -> None:
    on = await new_source(aconn)
    off = await new_source(aconn, enabled=False)
    provider = FakeMappingProvider(members={"alice": ["eng"]}, groups={"eng": ["github:team/x"]})
    mapped = await map_principals(provider, DirectoryIdentity("alice"))
    subject = Subject("user", "alice", mapped)
    entitlement = await evaluator.user_entitlement(aconn, subject)
    assert on in entitlement.sources
    assert off not in entitlement.sources
    assert entitlement.principals == subject.principals
    assert intersect({off}, entitlement) == intersect({uuid4()}, entitlement)


async def test_empty_mapping_gives_an_empty_entitlement(aconn: AConn) -> None:
    await new_source(aconn)
    mapped = await map_principals(FakeMappingProvider(), DirectoryIdentity("stranger"))
    assert mapped == frozenset()
    entitlement = await evaluator.user_entitlement(aconn, Subject("user", "stranger", mapped))
    assert entitlement == EMPTY_ENTITLEMENT
    assert intersect(None, entitlement).sources == frozenset()


async def test_entitlement_builders_refuse_the_wrong_caller_kind(aconn: AConn) -> None:
    with pytest.raises(ValueError, match="user subject"):
        await evaluator.user_entitlement(aconn, Subject("service", "indexer", []))
    with pytest.raises(ValueError, match="service identity"):
        await evaluator.service_entitlement(aconn, user("alice"))  # type: ignore[arg-type]


async def test_grant_to_a_service_own_principal(aconn: AConn) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    own_name, other_name = fresh_name(), fresh_name()
    await raw_grant(aconn, asset, [f"service:name/{own_name}"])
    for name in (own_name, other_name):
        await si.upsert(aconn, name)
        await si.set_sources(aconn, name, [source])
    own = await si.load(aconn, own_name)
    other = await si.load(aconn, other_name)

    async def sees(identity: si.ServiceIdentity) -> bool:
        effective = intersect(None, await evaluator.service_entitlement(aconn, identity))
        decision = await evaluator.decide(
            aconn, identity.subject(), effective, asset, freshness=FRESHNESS
        )
        return decision.visible

    assert await sees(own) is True
    assert await sees(other) is False
    user_scope = intersect(
        {source}, await evaluator.user_entitlement(aconn, user(own_name, "github:team/x"))
    )
    got = await evaluator.decide(
        aconn, user(own_name, "github:team/x"), user_scope, asset, freshness=FRESHNESS
    )
    assert got.reason == "no_grant"
    # Out of the service's scope, its own principal grants nothing.
    await si.set_sources(aconn, own_name, [])
    assert await sees(await si.load(aconn, own_name)) is False


async def test_grant_to_a_user_own_principal(aconn: AConn) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    await raw_grant(aconn, asset, ["user:id/alice"])
    provider = FakeMappingProvider(direct={"alice": ["github:team/x"], "bob": ["github:team/x"]})

    async def decision(identity: str) -> str:
        mapped = await map_principals(provider, DirectoryIdentity(identity))
        subject = Subject("user", identity, mapped)
        effective = intersect({source}, await evaluator.user_entitlement(aconn, subject))
        return (
            await evaluator.decide(aconn, subject, effective, asset, freshness=FRESHNESS)
        ).reason

    assert await decision("alice") == "visible"
    assert await decision("bob") == "no_grant"
    # Not known to the directory: own principal alone entitles to nothing.
    assert await decision("carol") == "out_of_scope"


async def test_entitlement_to_a_source_grants_no_item(aconn: AConn) -> None:
    source = await new_source(aconn)
    asset = await new_asset(aconn, source)
    await grant(aconn, asset, ["github:team/other"])
    subject = user("alice", "github:team/x")
    effective = intersect(None, await evaluator.user_entitlement(aconn, subject))
    assert source in effective.sources
    got = await evaluator.decide(aconn, subject, effective, asset, freshness=FRESHNESS)
    assert got.reason == "no_grant"
