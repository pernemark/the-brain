"""The evidence digest of known items (M04-27 criteria 1 to 5). Synthetic data only.

The function and the value; the catalog's reads and the engine's view on real PostgreSQL; the
contract kit's view.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core import connector_api
from brain.core.catalog import assets, evidence, known, sources
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    InvalidValue,
    KnownItem,
    KnownItemsUnavailable,
    Source,
    evidence_digest,
)
from brain.testing.connector_contract import Scenario, Step, run_contract
from brain.testing.connector_contract_known import KitView
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from tests.core.engine_support import make_rig
from tests.core.known_support import Known, KnownCallless, view_of
from tests.core.maintenance_support import Db

pytestmark = pytest.mark.anyio

A = "fake:group/a"
B = "fake:group/b"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
CANARY = "fake:group/canary-principal-5c1e"


# --- criterion 1: the function ------------------------------------------------------------------


def test_order_and_duplicates_do_not_matter() -> None:
    many = [f"fake:group/{n}" for n in range(50)]
    want = evidence_digest(many)
    for same in (many[::-1], [*many, *many[:7]], tuple(many), set(many), frozenset(many)):
        assert evidence_digest(same) == want
    assert evidence_digest(many[1:]) != want


def test_the_form_is_the_one_the_work_file_states() -> None:
    parts = [b"brain.evidence_digest.1", b"a:b", b"c:d"]
    framed = b"".join(len(p).to_bytes(8, "big") + p for p in parts)
    assert evidence_digest(["c:d", "a:b"]) == hashlib.sha256(framed).hexdigest()
    assert "evidence_digest" in connector_api.__all__


def test_no_two_sets_give_one_input() -> None:
    sets: list[list[str]] = [
        [],
        ["a:b", "c:d"],
        ["a:bc:d"],
        ["a:b c:d"],
        ["a:b\x00c:d"],
        ["a:b\nc:d"],
        ["a:bc", ":d"],
        ["a:b"],
        ["brain.evidence_digest.1"],
    ]
    assert len({evidence_digest(each) for each in sets}) == len(sets)


class Str(str):
    __slots__ = ()


@pytest.mark.parametrize("bad", ["a:b", b"a:b", None, iter(["a:b"]), {"a:b": 1}, [1], [Str("a:b")]])
def test_anything_but_a_plain_collection_of_strings_is_refused(bad: Any) -> None:
    with pytest.raises(InvalidValue, match=r"^principals must be a collection of strings$"):
        evidence_digest(bad)


def test_no_principal_reaches_an_error() -> None:
    assert len(evidence_digest(["x:\ud800" + CANARY])) == 64  # not encodable: still no error text
    with pytest.raises(InvalidValue) as info:
        evidence_digest([CANARY, None])  # type: ignore[list-item]
    assert "canary" not in repr(info.value) + str(info.value)


# --- the value, and criterion 5 -----------------------------------------------------------------


def test_the_field_is_last_optional_and_exact() -> None:
    assert [f.name for f in dataclasses.fields(KnownItem)][-1] == "evidence_digest"
    assert KnownItem("a", "p", False, None, None).evidence_digest is None
    for bad in (1, b"x", Str("x"), True):
        with pytest.raises(InvalidValue) as info:
            KnownItem("a", "p", False, None, None, bad)  # type: ignore[arg-type]
        assert str(info.value) == "a known item's evidence digest must be a string or None"
    one, other = (KnownItem("a", "p", False, None, None, d) for d in ("x", "y"))
    assert one != other


def test_no_text_of_a_known_item_holds_the_digest() -> None:
    digest = evidence_digest([CANARY])
    item = KnownItem("a", "p", False, None, None, digest)
    for text in (repr(item), str(item), f"{item}", repr([item])):
        assert digest not in text
        assert "digest" not in text
        assert "canary" not in text


# --- criterion 2: the catalog -------------------------------------------------------------------


async def add(db: Db, ext: str, source_id: UUID | None = None) -> UUID:
    result = await assets.apply_change(
        db.conn, assets.Change(source_id or db.source_id, ext, "added", "k1", path=f"{ext}.txt")
    )
    assert result.asset_id is not None
    return result.asset_id


async def digests(db: Db, *ids: str) -> dict[str, str | None]:
    """The digest of each item from ``lookup``; ``live_after`` must give the same live items."""
    found = await known.lookup(db.conn, db.source_id, ids)
    page = await known.live_after(db.conn, db.source_id, None, 1000)
    after = await known.live_after(db.conn, db.source_id, "!", 1000)
    live = {ext: item for ext, item in found.items() if not item.deleted}
    assert {i.external_id: i for i in page if i.external_id in ids} == live
    assert after == page
    return {ext: item.evidence_digest for ext, item in found.items()}


async def record(
    db: Db, asset: UUID, status: str, principals: Collection[str], at: datetime = T0
) -> bool:
    return (await evidence.record(db.conn, asset, status, principals, at)).is_current


async def test_only_a_current_grant_of_a_live_item_has_a_digest(mdb: Db) -> None:
    ids = {
        ext: await add(mdb, ext)
        for ext in ("known", "public", "none", "unknown", "error", "empty", "gone")
    }
    await record(mdb, ids["known"], "known", [B, A, B])
    await record(mdb, ids["public"], "known", ["public"])
    for ext in ("unknown", "error"):
        await record(mdb, ids[ext], "known", [A])
        await record(mdb, ids[ext], ext, [], T0 + timedelta(hours=1))
    await record(mdb, ids["empty"], "known", [])
    await record(mdb, ids["gone"], "known", [A])
    await assets.apply_change(mdb.conn, assets.Change(mdb.source_id, "gone", "deleted", "k2"))
    held = await mdb.one("SELECT current_evidence_id FROM assets WHERE external_id = 'gone'")
    assert held is not None  # the row stays, and still gives no digest
    found = await digests(mdb, *ids, "absent")
    assert found == {
        "known": evidence_digest([A, B]),
        "public": evidence_digest(["public"]),
        "none": None,
        "unknown": None,
        "error": None,
        "empty": None,
        "gone": None,
    }
    assert evidence_digest([]) not in found.values()


async def test_the_digest_follows_the_evidence_that_is_current(mdb: Db) -> None:
    asset = await add(mdb, "a")
    assert await record(mdb, asset, "known", [A], T0)
    assert await digests(mdb, "a") == {"a": evidence_digest([A])}
    assert await record(mdb, asset, "known", [B], T0 + timedelta(hours=2))
    assert await digests(mdb, "a") == {"a": evidence_digest([B])}
    # An older read is stored later and does not become current: the one that stayed counts.
    assert not await record(mdb, asset, "known", [A], T0 + timedelta(hours=1))
    assert await digests(mdb, "a") == {"a": evidence_digest([B])}


async def test_a_narrowing_that_did_not_become_current_leaves_no_digest(mdb: Db) -> None:
    asset = await add(mdb, "a")
    later = T0 + timedelta(hours=2)
    await record(mdb, asset, "known", [A, B], later)
    confirmed = await evidence.record_known(mdb.conn, asset, [A, B], T0, T0)
    assert not confirmed.is_current
    assert await digests(mdb, "a") == {"a": evidence_digest([A, B])}
    narrowed = await evidence.record_known(mdb.conn, asset, [A], T0, T0)
    assert not narrowed.is_current
    assert await digests(mdb, "a") == {"a": None}


async def test_an_item_of_another_source_is_never_read(mdb: Db) -> None:
    other = (await sources.upsert(mdb.conn, name="other", connector_type="fake")).id
    mine, theirs = await add(mdb, "same"), await add(mdb, "same", other)
    await record(mdb, theirs, "known", [B])
    assert await digests(mdb, "same") == {"same": None}
    await record(mdb, mine, "known", [A])
    assert await digests(mdb, "same") == {"same": evidence_digest([A])}
    asked = await evidence.granting_digests(mdb.conn, mdb.source_id, [mine, theirs])
    assert asked == {mine: evidence_digest([A])}


# --- criterion 3: the engine --------------------------------------------------------------------


async def held(source: Source, ext: str) -> str | None:
    """The digest the call's view gives for ``ext``, by both reads; "absent" without the item."""
    item = (await source.known.lookup([ext])).get(ext)
    live = {i.external_id: i for i in await source.known.live_after(None, 1000)}
    assert live.get(ext) == item
    return "absent" if item is None else item.evidence_digest


async def test_a_sync_sees_earlier_batches_and_a_reconcile(engine_url: str) -> None:
    seen: list[dict[str, str | None]] = []

    class Looking(Known):
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            seen.append({ext: await held(source, ext) for ext in ("i0", "i1", "i2")})
            return await super().changes(source, checkpoint)

    async with make_rig(engine_url, connector_cls=Looking, page_size=2, sync_batch_size=2) as rig:
        for ext in ("i0", "i1", "i2"):
            rig.add(ext, b"one", "g")
        rig.backend.unknown.add("i1")
        await rig.sync()
        g, h = (evidence_digest([rig.principal(name)]) for name in ("g", "h"))
        assert seen == [
            dict.fromkeys(("i0", "i1", "i2"), "absent"),
            {"i0": g, "i1": None, "i2": "absent"},
        ]
        # Only the reconcile reads the new evidence: the source reports no change for it.
        rig.backend.set_permissions("i0", [rig.principal("h")])
        rig.backend.unknown.discard("i1")
        await rig.reconcile()
        seen.clear()
        await rig.sync()
        assert seen[0] == {"i0": h, "i1": g, "i2": g}


async def test_within_a_batch_an_item_sees_what_an_earlier_one_stored(engine_url: str) -> None:
    async with make_rig(engine_url, connector_cls=KnownCallless) as rig:
        rig.add("a", b"one", "g")
        rig.add("b", b"two", "g")
        await rig.sync()
        rig.backend.set_permissions("a", [rig.principal("h")])
        rig.backend.change("a", b"one again")
        rig.backend.change("b", b"two again")
        seen: dict[str, str | None] = {}

        async def look(source: Source, ext: str) -> None:
            seen[ext] = await held(source, "a")

        assert isinstance(rig.connector, Known)
        rig.connector.in_permissions = look
        await rig.sync()
        g, h = (evidence_digest([rig.principal(name)]) for name in ("g", "h"))
        assert seen == {"a": g, "b": h}


async def test_a_reconcile_sees_the_committed_state(engine_url: str) -> None:
    seen: list[tuple[str, str | None]] = []

    class Looking(Known):
        async def discover(self, source: Source) -> Any:
            seen.append(("discover", await held(source, "a")))
            return await super().discover(source)

    async with make_rig(engine_url, connector_cls=Looking) as rig:
        rig.add("a", b"one", "g")
        await rig.sync()
        rig.backend.set_permissions("a", [rig.principal("h")])

        async def look(source: Source, ext: str) -> None:
            seen.append(("permissions", await held(source, "a")))

        assert isinstance(rig.connector, Known)
        rig.connector.in_permissions = look
        await rig.reconcile()
        g, h = (evidence_digest([rig.principal(name)]) for name in ("g", "h"))
        # an item that names somebody new is read twice (M12-104), both times before the write
        assert seen == [("discover", g), ("permissions", g), ("permissions", g)]
        assert (await view_of(rig))["a"].evidence_digest == h


async def test_an_error_of_the_view_holds_no_principal(engine_url: str) -> None:
    """Criterion 5: a statement that fails in the evidence read is the fixed error."""
    errors: list[KnownItemsUnavailable] = []

    class Looking(Known):
        async def discover(self, source: Source) -> Any:
            with pytest.raises(KnownItemsUnavailable) as info:
                await source.known.lookup(["a"])
            errors.append(info.value)
            return await super().discover(source)

    async with make_rig(engine_url, connector_cls=Looking) as rig:
        rig.add("a", b"one", "canary-principal")
        await rig.sync()
        digest = evidence_digest([rig.principal("canary-principal")])

        async def failing(conn: Any, source_id: UUID, asset_ids: list[UUID]) -> dict[UUID, str]:
            raise RuntimeError(f"canary-principal {digest}")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(evidence, "granting_digests", failing)
            await rig.reconcile()
    (error,) = errors
    assert str(error) == "the known items are not available"
    assert error.__cause__ is None
    assert error.__suppress_context__


# --- criterion 4: the kit -----------------------------------------------------------------------


async def test_the_kit_view_holds_the_last_answer() -> None:
    view = KitView()

    async def now() -> str | None:
        return (await view.lookup(("a",)))["a"].evidence_digest

    view.answered("a", [A])  # an item no change reported: the catalog has no row for it
    assert await view.lookup(("a",)) == {}
    view.apply([Change("added", "a", "k1", "p", "r1")])
    assert await now() is None  # before the first answer
    view.answered("a", [B, A])
    assert await now() == evidence_digest([A, B])
    view.apply([Change("changed", "a", "k2", "q", "r2")])
    assert await now() == evidence_digest([A, B])
    view.answered("a", ())
    assert await now() is None
    view.answered("a", {A})
    view.apply([Change("deleted", "a", "k3")])
    assert await now() is None
    view.answered("a", {A})  # a deleted item never has one
    assert await now() is None
    view.apply([Change("added", "a", "k4", "p", "r1")])
    assert await now() is None  # not the answer of before the deletion


async def kit_digests(
    steps: list[Step], backend: FakeBackend, cls: type[FakeConnector] = FakeConnector
) -> list[str | None]:
    """What the first ``changes`` of each step after the first saw for the item ``a``."""
    seen: list[str | None] = []
    source_of_run: list[Source] = []

    class Spy(cls):  # type: ignore[misc, valid-type]
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            source_of_run.append(source)
            result: ChangeBatch = await super().changes(source, checkpoint)
            return result

    def looking(step: Step) -> Step:
        async def apply() -> None:
            if source_of_run:
                seen.append(await held(source_of_run[-1], "a"))
            step.apply()

        return dataclasses.replace(step, apply=apply)

    end = Step("end", lambda: None, denied=steps[-1].denied)
    run = Scenario(make_source(), [looking(step) for step in (*steps, end)])
    await run_contract(lambda: Spy(backend), run)
    return seen


async def test_the_kit_gives_the_next_step_the_answers_of_this_one() -> None:
    """Evidence that changes between two steps, becomes unknown, returns, and is denied."""
    backend = FakeBackend()

    steps = [
        Step(
            "add",
            lambda: backend.add("a", "a.md", b"1", principals=[A]),
            expect={"a": "added"},
            principals={"a": frozenset({A})},
        ),
        Step(
            "other principals",
            lambda: backend.set_permissions("a", [A, B]),
            principals={"a": frozenset({A, B})},
        ),
        Step("unknown", lambda: backend.unknown.add("a"), unknown=frozenset({"a"})),
        Step(
            "known again",
            lambda: backend.unknown.discard("a"),
            principals={"a": frozenset({A, B})},
        ),
        Step(
            "denied",
            lambda: backend.denied.add("a"),
            principals={"a": frozenset()},
            denied=frozenset({"a"}),
        ),
    ]
    both = evidence_digest([A, B])
    assert await kit_digests(steps, backend) == [evidence_digest([A]), both, None, both, None]


async def test_known_evidence_without_principals_has_no_digest_in_the_kit() -> None:
    backend = FakeBackend()
    empty = {"a": frozenset[str]()}
    steps = [
        Step("add", lambda: backend.add("a", "a.md", b"1", principals=[A]), expect={"a": "added"}),
        Step("nobody", lambda: backend.set_permissions("a", []), principals=empty),
    ]
    assert await kit_digests(steps, backend) == [evidence_digest([A]), None]
