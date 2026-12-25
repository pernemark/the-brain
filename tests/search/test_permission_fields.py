"""The permission fields and their refresh (M08-3 criteria 6 and 8)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.permissions import collection_states, index_terms_policy
from brain.permissions.evaluator import freshness_from_settings
from brain.permissions.index_terms import terms_for_assets
from brain.permissions.index_terms_policy import QueryFilter, principal_term
from brain.search import chunks_calc, index_ledger
from brain.testing.fake_embedder import FakeEmbedder
from tests.search.support import ALICE, BOB, Recording, World, lines


async def _expected(world: World, asset: UUID) -> dict[str, object]:
    async with world.connect() as conn:
        found = await terms_for_assets(
            conn, [asset], freshness=freshness_from_settings(world.settings)
        )
    return found[asset].fields()


def _perm(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key.startswith("perm_")}


def _any_filter(source: str) -> QueryFilter:
    return QueryFilter(1, (principal_term(ALICE),), (source,), 0)


@pytest.mark.anyio
async def test_every_document_carries_the_terms_exactly(world: World) -> None:
    source = await world.source()
    cases = {
        "known": await world.add(source, "known", principals=(ALICE, BOB)),
        "none": await world.add(source, "none", principals=None),
        "unknown": await world.add(source, "unknown", principals=None),
        "malformed": await world.add(source, "malformed", principals=(ALICE,)),
        "public": await world.add(source, "public", principals=("public",)),
    }
    await world.grant(cases["unknown"], (), status="unknown")
    await world.execute(  # evidence is append-only: a bad row becomes the current one
        "WITH bad AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "VALUES (%s, 'known', ARRAY['not a principal'], now()) RETURNING asset_id, id) "
        "UPDATE assets SET current_evidence_id = bad.id FROM bad WHERE assets.id = bad.asset_id",
        cases["malformed"],
    )
    await world.run(source)
    for name, asset in cases.items():
        (document,) = await world.of(asset)
        assert _perm(document) == await _expected(world, asset), name
        assert ("perm_evidence" in document) == (name != "none"), name
        usable = name in ("known", "public")
        assert (document["perm_terms"] != []) == usable, name
        assert (document["perm_fresh_until"] > 0) == usable, name
        if not usable:
            assert not index_terms_policy.matches(document, _any_filter(str(source))), name
    (known,) = await world.of(cases["known"])
    assert index_terms_policy.matches(known, _any_filter(str(source)))
    mapping = (await world.call("GET", f"/{world.alias}/_mapping")).json()
    text = str(mapping)
    assert "null_value" not in text
    assert "copy_to" not in text


@pytest.mark.anyio
async def test_an_asset_deleted_between_the_reads_loses_its_documents(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    old = await world.add(source, "old")
    await world.run(source)
    await world.add(source, "old", lines("second"), kind="changed", principals=None)
    new = await world.add(source, "new")
    real = index_ledger.pending_page

    async def then_delete(*args: Any, **kwargs: Any) -> list[index_ledger.Pending]:
        page = await real(*args, **kwargs)
        if page:
            await world.delete(source, "old")
            await world.delete(source, "new")
        return page

    monkeypatch.setattr(index_ledger, "pending_page", then_delete)
    await world.run(source)
    assert await world.of(old) == []
    assert await world.of(new) == []
    assert await world.entries() == {}


class Indexed:
    """One asset of two chunks, indexed once; then what a second run did."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.embedder = FakeEmbedder(8)

    async def make(self, *, principals: tuple[str, ...] = (ALICE, BOB)) -> None:
        self.source = await self.world.source()
        self.collection = await self.world.collection(self.source)
        self.asset = await self.world.add(
            self.source,
            "a.md",
            lines("first words", "second words"),
            collection=self.collection,
            principals=principals,
        )
        await self.world.run(self.source, self.embedder)
        self.before = await self.world.of(self.asset)
        assert len(self.before) == 2
        self.calls = len(self.embedder.calls)
        self.gets = len(self.world.store.gets)

    async def rerun(self) -> list[dict[str, Any]]:
        await self.world.run(self.source, self.embedder)
        return await self.world.of(self.asset)

    def nothing_was_read(self, after: list[dict[str, Any]]) -> None:
        assert len(self.embedder.calls) == self.calls
        assert len(self.world.store.gets) == self.gets
        for old, new in zip(self.before, after, strict=True):
            assert (new["vector"], new["space_key"], new["body"]) == (
                old["vector"],
                old["space_key"],
                old["body"],
            )


@pytest.fixture
async def indexed(world: World, monkeypatch: pytest.MonkeyPatch) -> Indexed:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 15)
    made = Indexed(world)
    await made.make()
    return made


@pytest.mark.anyio
async def test_new_evidence_with_the_same_principals(world: World, indexed: Indexed) -> None:
    evidence = await world.grant(indexed.asset, (ALICE, BOB), age=timedelta())
    after = await indexed.rerun()
    indexed.nothing_was_read(after)
    for old, new in zip(indexed.before, after, strict=True):
        assert new["perm_evidence"] == str(evidence) != old["perm_evidence"]
        assert new["perm_fresh_until"] > old["perm_fresh_until"]
        assert _perm(new) == await _expected(world, indexed.asset)
    assert (await world.entries())[indexed.asset]["evidence_id"] == evidence


@pytest.mark.anyio
async def test_a_revocation_removes_the_term_from_every_chunk(
    world: World, indexed: Indexed
) -> None:
    await world.grant(indexed.asset, (ALICE,), age=timedelta())
    after = await indexed.rerun()
    indexed.nothing_was_read(after)
    assert [d["perm_terms"] for d in after] == [[principal_term(ALICE)]] * 2


@pytest.mark.anyio
async def test_a_new_freshness_window_refreshes(world: World, indexed: Indexed) -> None:
    world.settings = world.make_settings(permission_freshness={"fake": 172_800})
    after = await indexed.rerun()
    indexed.nothing_was_read(after)
    for old, new in zip(indexed.before, after, strict=True):
        assert new["perm_fresh_until"] == old["perm_fresh_until"] + 86_400_000
    assert (await world.entries())[indexed.asset]["terms_layout"] == "1:172800"


@pytest.mark.anyio
async def test_a_deletion_and_a_restore_reach_the_index(world: World, indexed: Indexed) -> None:
    await world.delete(indexed.source, "a.md")
    assert await indexed.rerun() == []
    assert await world.entries() == {}
    await world.add(indexed.source, "a.md", lines("back again"), kind="added")
    assert [d["body"] for d in await indexed.rerun()] == ["back again"]


@pytest.mark.anyio
async def test_a_retired_collection_leaves_and_returns(world: World, indexed: Indexed) -> None:
    async with world.connect() as conn:
        await collection_states.retire(conn, indexed.collection)
    transport = Recording()
    await world.run(indexed.source, indexed.embedder, transport)
    assert await world.of(indexed.asset) == []
    assert await world.entries() == {}
    assert "POST /_bulk" in transport.requests
    transport = Recording()
    await world.run(indexed.source, indexed.embedder, transport)  # stays pending, costs nothing
    assert len(indexed.embedder.calls) == indexed.calls
    assert len(world.store.gets) == indexed.gets
    sent = [request for request in transport.requests if not request.startswith("GET ")]
    assert sent == await world.counted()
    async with world.connect() as conn:
        await collection_states.reinstate(conn, indexed.collection)
    assert len(await indexed.rerun()) == 2


@pytest.mark.anyio
async def test_a_missing_document_is_rewritten_by_the_refresh(
    world: World, indexed: Indexed
) -> None:
    await world.call("DELETE", f"/{(await world.indexes())[0]}/_doc/{indexed.asset}:1")
    await world.grant(indexed.asset, (BOB,), age=timedelta())
    after = await indexed.rerun()
    assert [d["chunk"] for d in after] == [0, 1]
    assert [d["perm_terms"] for d in after] == [[principal_term(BOB)]] * 2
    assert len(indexed.embedder.calls) > indexed.calls
