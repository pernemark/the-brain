"""Exact types in the catalog and service identities (M02-5 amendment M02-10 3, 4 and 7).

Each value a caller could subclass is checked with ``is_exactly`` before it is compared, hashed or
iterated, so the caller's own methods never run in the catalog. Every refusal has fixed text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core import service_identities
from brain.core.catalog import assets, evidence, revisions, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import InvalidInput, RevisionConflict
from brain.core.catalog.revisions import RevisionInput
from brain.core.service_identities import InvalidServiceIdentity
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import sha

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-91c2"


class EqualsEverything(str):
    """A ``str`` subclass that is equal to every string: it would skip a hash comparison."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


class LyingClass:
    """Reports ``list`` as its class, but its type is not ``list``."""

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        return list

    def __iter__(self) -> Any:
        raise RuntimeError(CANARY)


class ExplodingList(list[str]):
    def __iter__(self) -> Any:
        raise RuntimeError(CANARY)


async def stored_asset(aconn: AConn, source_id: UUID) -> UUID:
    result = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "added",
            "c1",
            path="docs/a.md",
            revision=RevisionInput("rev-1", content_hash=sha("rev-1")),
        ),
    )
    assert result.asset_id is not None
    return result.asset_id


async def test_a_str_subclass_equal_to_everything_cannot_skip_the_revision_conflict(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await stored_asset(aconn, source_id)
    with pytest.raises(InvalidInput) as info:
        RevisionInput("rev-1", content_hash=EqualsEverything(sha("other")))
    assert str(info.value) == "content hash must be a string"
    # The honest conflict is still raised for a plain str, and nothing was stored by the refusal.
    with pytest.raises(RevisionConflict):
        await revisions.record(aconn, asset_id, RevisionInput("rev-1", content_hash=sha("other")))
    cursor = await aconn.execute(
        "SELECT count(*), min(content_hash) FROM asset_revisions WHERE asset_id = %s", (asset_id,)
    )
    assert await cursor.fetchone() == (1, sha("rev-1"))


@pytest.mark.parametrize("bad", [7, None, b"rev", EqualsEverything("rev"), ["rev"]])
def test_source_revision_must_be_exactly_a_str(bad: Any) -> None:
    with pytest.raises(InvalidInput) as info:
        RevisionInput(bad, content_hash=sha("x"))
    assert str(info.value) == "source revision must be a string"
    assert info.value.__context__ is None
    assert info.value.__cause__ is None


@pytest.mark.parametrize("bad", [7, b"x" * 64, EqualsEverything(sha("x"))])
def test_content_hash_must_be_exactly_a_str(bad: Any) -> None:
    with pytest.raises(InvalidInput):
        RevisionInput("rev", content_hash=bad)


@pytest.mark.parametrize("bad", [LyingClass(), ExplodingList(["fake:group/a"]), "fake:group/a"])
async def test_evidence_refuses_a_principal_collection_that_is_not_exactly_a_builtin(
    aconn: AConn, source_id: UUID, bad: Any
) -> None:
    asset_id = await stored_asset(aconn, source_id)
    with pytest.raises(InvalidInput) as info:
        evidence.validated_principals(bad)
    assert info.value.__context__ is None
    assert CANARY not in str(info.value)
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "known", bad, datetime.now(UTC))
    cursor = await aconn.execute(
        "SELECT count(*) FROM permission_evidence WHERE asset_id = %s", (asset_id,)
    )
    assert await cursor.fetchone() == (0,)


@pytest.mark.parametrize("good", [["fake:group/a"], ("fake:group/a",), {"fake:group/a"}])
def test_the_four_builtin_collections_are_accepted(good: Any) -> None:
    assert evidence.validated_principals(good) == ["fake:group/a"]
    assert evidence.validated_principals(frozenset(good)) == ["fake:group/a"]


@pytest.mark.parametrize("bad", [LyingClass(), ExplodingList(["fake:group/a"]), "fake:group/a"])
def test_service_identities_refuse_a_principal_collection_that_is_not_exactly_a_builtin(
    bad: Any,
) -> None:
    with pytest.raises(InvalidServiceIdentity) as info:
        service_identities.validated_principals(bad)
    assert info.value.__context__ is None
    assert CANARY not in str(info.value)


@pytest.mark.parametrize("bad", [LyingClass(), ExplodingList(), "abc"])
async def test_service_identities_refuse_a_source_collection_that_is_not_exactly_a_builtin(
    aconn: AConn, bad: Any
) -> None:
    name = f"svc-{uuid4().hex[:8]}"
    await service_identities.upsert(aconn, name)
    with pytest.raises(InvalidServiceIdentity) as info:
        await service_identities.set_sources(aconn, name, bad)
    assert info.value.__context__ is None
    assert CANARY not in str(info.value)


@pytest.mark.parametrize(
    "name", ["Wiki", "wiki ", " wiki", "\uff57iki", "wi ki", "", "1wiki", "w" * 33]
)
async def test_a_connector_type_outside_the_grammar_is_refused_at_write(
    aconn: AConn, name: str
) -> None:
    with pytest.raises(InvalidInput) as info:
        await sources.upsert(aconn, name=f"source-{uuid4()}", connector_type=name)
    assert str(info.value) == "connector type must match [a-z][a-z0-9-]{0,31}"


@pytest.mark.parametrize("bad", [None, 7, b"wiki"])
async def test_a_connector_type_must_be_a_str(aconn: AConn, bad: Any) -> None:
    with pytest.raises(InvalidInput):
        await sources.upsert(aconn, name=f"source-{uuid4()}", connector_type=bad)


@pytest.mark.parametrize("name", ["wiki", "git-hub", "a", "w" * 32])
async def test_a_connector_type_in_the_grammar_is_accepted(aconn: AConn, name: str) -> None:
    created = await sources.upsert(aconn, name=f"source-{uuid4()}", connector_type=name)
    assert created.connector_type == name


# --- evidence.record stores the normalised UTC read_at (amendment M02-10 3) -----------------------


class SpyConnection:
    """Forwards to a real connection and keeps the parameters of every statement."""

    def __init__(self, conn: AConn) -> None:
        self._conn = conn
        self.calls: list[tuple[str, Any]] = []

    def transaction(self) -> Any:
        return self._conn.transaction()

    async def execute(self, query: Any, params: Any = None) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        self.calls.append((text, params))
        return await self._conn.execute(query, params)


async def test_record_sends_a_new_utc_datetime_not_the_callers_object(
    aconn: AConn, source_id: UUID
) -> None:
    """Kills two mutants: `_checked_read_at` returning its argument instead of the normalised
    value, and `record` dropping the assignment of the normalised value."""
    asset_id = await stored_asset(aconn, source_id)
    given = datetime.now(timezone(timedelta(hours=-5))) - timedelta(minutes=1)
    spy = SpyConnection(aconn)
    await evidence.record(spy, asset_id, "known", ["fake:group/a"], given)  # type: ignore[arg-type]
    inserts = [p for q, p in spy.calls if q.lstrip().startswith("INSERT INTO permission_evidence")]
    assert len(inserts) == 1
    sent = inserts[0][3]
    assert sent is not given
    assert type(sent) is datetime
    assert sent.tzinfo is UTC
    assert sent == given  # the same instant
