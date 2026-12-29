"""``evidence_withdrawal``: of a read, only what it takes away (``docs/work/M12-95.md`` decision 3).
Real PostgreSQL, synthetic principals."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets, evidence, evidence_withdrawal
from brain.core.catalog.errors import InvalidInput, UnknownAsset
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.helpers import past, sha
from tests.core.catalog.removal_support import until_blocked
from tests.core.catalog.test_evidence import evidence_rows
from tests.core.engine_support import AConn

pytestmark = pytest.mark.anyio

G, H, K = "fake:group/g", "fake:group/h", "fake:group/k"
PUBLIC = "public"


@pytest.fixture
async def asset_id(aconn: AConn, source_id: UUID) -> UUID:
    revision = RevisionInput("rev-1", content_hash=sha("rev-1"))
    done = await assets.apply_change(
        aconn,
        assets.Change(source_id, "doc-1", "added", "c1", path="docs/a.md", revision=revision),
    )
    assert done.asset_id is not None
    return done.asset_id


async def current(conn: AConn, asset_id: UUID) -> tuple[str, list[str], datetime]:
    cursor = await conn.execute(
        "SELECT e.status, e.principals, e.read_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id WHERE a.id = %s",
        (asset_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    return row[0], sorted(row[1]), row[2]


@pytest.mark.parametrize(
    ("held", "read", "left"),
    [
        ([G, H], [G], "recorded"),
        ([G, H], [H, G], "recorded"),
        ([G], [], "recorded"),
        ([], [], "recorded"),
        ([PUBLIC, G], [PUBLIC], "recorded"),
        ([PUBLIC], [G], "recorded"),  # ``public`` names everybody: nobody is new
        ([G], [H], "hidden"),
        ([G, H], [G, K], [G]),  # those in both, with the time of the read
        ([G], [PUBLIC], [G]),
        ([G], [G, H], [G]),
        ([G], [G, PUBLIC], [G]),
        ([], [G], "kept"),
    ],
)
async def test_a_known_read_against_known_evidence(
    aconn: AConn, asset_id: UUID, held: Sequence[str], read: Sequence[str], left: str | list[str]
) -> None:
    """Mutations: record the read whatever it names; throw it away when it names somebody new;
    ``error`` or nothing in place of those in both (M12-100 decision 4 a); ``public`` compared as
    a string."""
    before, at, now = past(60), past(30), past(20)
    await evidence.record(aconn, asset_id, "known", held, before)

    recorded = await evidence_withdrawal.record_withdrawal(aconn, asset_id, "known", read, at, now)

    if isinstance(left, list):
        wanted = ("known", left, at)
    else:
        wanted = {
            "recorded": ("known", sorted(read), at),
            "hidden": ("error", [], now),
            "kept": ("known", sorted(held), before),
        }[left]
    assert await current(aconn, asset_id) == wanted
    assert (recorded is None) is (left == "kept")
    if recorded is not None:
        assert recorded.narrowed is (left not in ("recorded",))
    assert len(await evidence_rows(aconn, asset_id)) == (1 if left == "kept" else 2)


@pytest.mark.parametrize("status", ["unknown", "error"])
async def test_a_failed_read_hides_what_was_shown(
    aconn: AConn, asset_id: UUID, status: str
) -> None:
    await evidence.record(aconn, asset_id, "known", [G], past(60))
    assert await evidence_withdrawal.record_withdrawal(aconn, asset_id, status, (), None, past(20))
    assert (await current(aconn, asset_id))[:2] == (status, [])


@pytest.mark.parametrize("status", ["known", "unknown", "error"])
@pytest.mark.parametrize("held", ["unknown", "error", None])
async def test_nothing_is_written_where_nothing_is_shown(
    aconn: AConn, asset_id: UUID, held: str | None, status: str
) -> None:
    if held is not None:
        await evidence.record_unreadable(aconn, asset_id, held, past(60))
    before, pointer = (
        await evidence_rows(aconn, asset_id),
        await assets.current_evidence_id(aconn, asset_id),
    )
    read = [G] if status == "known" else []
    assert (
        await evidence_withdrawal.record_withdrawal(
            aconn, asset_id, status, read, past(30), past(20)
        )
        is None
    )
    assert await evidence_rows(aconn, asset_id) == before
    assert await assets.current_evidence_id(aconn, asset_id) == pointer


async def test_a_read_dated_before_the_evidence_still_takes_away(
    aconn: AConn, asset_id: UUID
) -> None:
    """As ``record_known``: a narrower read that does not become current hides the item."""
    await evidence.record(aconn, asset_id, "known", [G, H], past(30))
    recorded = await evidence_withdrawal.record_withdrawal(
        aconn, asset_id, "known", [G], past(60), past(20)
    )
    assert recorded is not None
    assert not recorded.is_current
    assert (await current(aconn, asset_id))[:2] == ("unknown", [])


async def test_an_older_read_that_adds_and_lacks_somebody_hides(
    aconn: AConn, asset_id: UUID
) -> None:
    held_at = past(30)
    await evidence.record(aconn, asset_id, "known", [G], held_at)
    await evidence_withdrawal.record_withdrawal(aconn, asset_id, "known", [H], past(60), past(50))
    assert await current(aconn, asset_id) == ("error", [], held_at)


async def test_bad_input_and_an_unknown_asset_are_refused(aconn: AConn, asset_id: UUID) -> None:
    await evidence.record(aconn, asset_id, "known", [G], past(60))
    before = await evidence_rows(aconn, asset_id)
    with pytest.raises(InvalidInput):
        await evidence_withdrawal.record_withdrawal(
            aconn, asset_id, "known", ["bad"], past(30), past(20)
        )
    with pytest.raises(InvalidInput):
        await evidence_withdrawal.record_withdrawal(
            aconn, asset_id, "other", (), past(30), past(20)
        )
    with pytest.raises(InvalidInput):
        await evidence_withdrawal.record_withdrawal(aconn, asset_id, "known", [G], None, past(20))
    assert await evidence_rows(aconn, asset_id) == before
    with pytest.raises(UnknownAsset):
        await evidence_withdrawal.record_withdrawal(
            aconn, uuid4(), "known", [G], past(30), past(20)
        )


async def test_known_asset_names_only_a_live_one_that_is_shown(
    aconn: AConn, asset_id: UUID
) -> None:
    cursor = await aconn.execute(
        "SELECT source_id, external_id FROM assets WHERE id = %s", (asset_id,)
    )
    row = await cursor.fetchone()
    assert row is not None
    assert await evidence.known_asset(aconn, *row) is None
    await evidence.record(aconn, asset_id, "known", [G], past(60))
    assert await evidence.known_asset(aconn, *row) == asset_id
    assert await evidence.known_asset(aconn, uuid4(), row[1]) is None
    await aconn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (asset_id,))
    assert await evidence.known_asset(aconn, *row) is None
    await aconn.execute("UPDATE assets SET deleted_at = NULL WHERE id = %s", (asset_id,))
    await evidence.record_unreadable(aconn, asset_id, "error", past(20))
    assert await evidence.known_asset(aconn, *row) is None


async def test_a_right_that_another_writer_takes_away_meanwhile_stays_away(
    aconn: AConn, asset_id: UUID, migrated_database_url: str
) -> None:
    """The read names ``g`` and ``h``, as the evidence does when it is compared without the lock;
    the other writer has withdrawn ``h``. Mutation: the asset is not locked first."""
    await evidence.record(aconn, asset_id, "known", [G, H], past(60))
    async with (
        await AConn.connect(migrated_database_url, autocommit=True) as writer,
        await AConn.connect(migrated_database_url, autocommit=True) as holder,
    ):
        async with asyncio.TaskGroup() as group, holder.transaction():
            await evidence.record(holder, asset_id, "known", [G], past(40))
            late = group.create_task(
                evidence_withdrawal.record_withdrawal(
                    writer, asset_id, "known", [G, H], past(30), past(20)
                )
            )
            await until_blocked(aconn, writer, holder)
        written = late.result()
        assert written is not None
        assert written.narrowed  # those in both, and ``h`` is in neither
    assert (await current(aconn, asset_id))[:2] == ("known", [G])
