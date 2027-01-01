"""An operator removes the stored copy of an earlier revision (M12-111 criteria 1 to 6), on real
PostgreSQL, S3 and OpenSearch. Synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import content_check, content_purge
from brain.core.catalog import purge as catalog
from brain.core.catalog import revision_removal as rows
from brain.core.catalog.errors import RevisionConflict
from brain.core.content_store import ContentStoreUnavailable
from brain.core.s3_content_store import S3ContentStore
from brain.operations import revisions_calc as calc
from brain.operations import revisions_run
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.read_support import pool_settings, reads_app
from tests.core.retired_support import HOLD_SRC
from tests.operations.purge_support import PurgeWorld, columns_holding, purge_world
from tests.operations.revisions_support import (
    ALPHA,
    BETA,
    GAMMA,
    ITEM,
    OLD,
    RETAG,
    SIBLING,
    History,
    history,
    sha,
)

pytestmark = pytest.mark.anyio

EMPTIED = ("removed", None, None, None, None, "removed_by_operator")


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


async def current_text(made: History) -> None:
    ((hashed,),) = await made.world.rows(
        "SELECT r.content_hash FROM assets a JOIN asset_revisions r ON "
        "r.id = a.current_revision_id WHERE a.id = %s",
        made.asset,
    )
    assert hashed == sha(GAMMA)
    assert await made.held(GAMMA)


async def left(made: History) -> dict[str, int]:
    """What points at the earlier revisions and at the bytes of ``beta``."""
    ids = made.earlier
    found = {}
    for table, column in (
        ("revision_extractions", "revision_id"),
        ("extraction_stalls", "revision_id"),
        ("relationship_evidence", "evidence_revision_id"),
        ("code_index_files", "revision_id"),
        ("search_index_entries", "revision_id"),
    ):
        ((found[table],),) = await made.world.rows(
            f"SELECT count(*) FROM {table} WHERE {column} = ANY(%s)", ids
        )
    ((found["extractions"],),) = await made.world.rows(
        "SELECT count(*) FROM extractions WHERE content_hash = %s", sha(BETA)
    )
    return found


# --- 1: what is left -----------------------------------------------------------------------------


async def test_a_count_lists_the_earlier_revisions_without_text(world: PurgeWorld) -> None:
    made = await history(world)
    before = await world.everything()
    report = (await made.count()).report()
    assert await world.everything() == before
    listed = {each["id"]: each for each in report["revisions"]}
    assert set(listed) == {str(each) for each in made.earlier}
    assert listed[str(made.ids["alpha"])]["shared"] == 1  # the sibling
    assert listed[str(made.ids["beta"])]["shared"] == 1  # the retag
    assert listed[str(made.ids["beta"])]["size"] == len(BETA.encode())
    assert {each["state"] for each in listed.values()} == {"fetched"}
    assert OLD not in repr(report)


async def test_one_and_then_all_earlier(world: PurgeWorld) -> None:
    made = await history(world)
    assert await columns_holding(world.url, OLD) != set() or await made.held(BETA)
    assert (await left(made))["extractions"] > 0

    done = await made.remove("beta")
    assert (list(done.removed), list(done.unfinished)) == ([made.ids["beta"]], [])
    assert done.held_elsewhere == 1
    assert await made.row("beta") == EMPTIED
    assert (await made.row("retag"))[:2] == ("fetched", sha(BETA))
    assert await made.held(BETA)  # the retag holds the same bytes
    await current_text(made)

    done = await made.remove()
    assert set(done.removed) == {made.ids["alpha"], made.ids["retag"]}
    assert done.held_elsewhere == 1  # the sibling's
    for name in ("alpha", "beta", "retag"):
        assert await made.row(name) == EMPTIED
    assert not await made.held(BETA)
    assert await made.held(ALPHA)
    assert await left(made) == dict.fromkeys(await left(made), 0)
    assert await columns_holding(world.url, OLD) == set()
    assert await world.traces(OLD) == []
    assert sha(BETA) not in made.blobs()
    await current_text(made)
    await made.accounted()
    (count,) = [(await made.count()).report()]
    assert {each["state"] for each in count["revisions"]} == {"removed"}
    sibling = await world.id_of(SIBLING)
    assert await world.rows(
        "SELECT crawl_status FROM asset_revisions WHERE asset_id = %s", sibling
    ) == [("fetched",)]


async def test_the_index_holds_only_current_revisions(world: PurgeWorld) -> None:
    await history(world)
    current = {
        str(found)
        for (found,) in await world.rows("SELECT current_revision_id FROM assets")
        if found is not None
    }
    documents = [d for index in (await world.documents()).values() for d in index.values()]
    assert documents
    assert {d["revision_id"] for d in documents} <= current


# --- 2: no reader after the first transaction ----------------------------------------------------


class Stop(Exception):
    """The run is ended at this point."""


@contextlib.contextmanager
def stopped(monkeypatch: pytest.MonkeyPatch, where: str) -> Any:
    """``where``: after step 1, between two blobs of step 2, or after step 2."""
    with monkeypatch.context() as patch:
        if where == "after_one":

            async def stored(*_: Any) -> None:
                raise Stop

            patch.setattr(revisions_run, "_stored", stored)
        elif where == "in_two":
            real = content_purge.purge_blob
            calls: list[Any] = []

            async def once(*args: Any) -> bool:
                if calls:
                    raise Stop
                calls.append(1)
                return await real(*args)

            patch.setattr(content_purge, "purge_blob", once)
        else:

            async def clear(*_: Any) -> None:
                raise Stop

            patch.setattr(rows, "clear_hash", clear)
        yield


async def reads_of(
    world: PurgeWorld, tmp: Path, made: History, revisions: list[str]
) -> list[tuple[int, str]]:
    """The status and text of ``GET /read`` of the item for each source revision, and by anchor."""
    secrets = tmp / "read-secrets"
    secrets.mkdir(exist_ok=True)
    for file in Path(world.fields["secrets_dir"]).iterdir():
        (secrets / file.name).write_text(file.read_text())
    keys = ("search_url", "search_index", "content_store_endpoint", "content_store_bucket")
    settings = pool_settings(
        world.url,
        secrets,
        content_store_region="us-east-1",
        **{key: world.fields[key] for key in keys},
    )
    principal = world.hold.rig.principal("g")
    reads = reads_app(settings, mapping=FakeMappingProvider(direct={"alice": [principal]}))
    found = []
    async with reads.app.router.lifespan_context(reads.app):
        for revision in revisions:
            for anchor in ({}, {"range": "lines=1"}):
                answer = await reads.get(
                    f"/read/{made.asset}",
                    reads.token("user", "alice"),
                    params={"revision": revision, **anchor},
                )
                body = answer.text.replace(revision, "R")
                found.append((answer.status_code, re.sub(r'"(request|run)_id":"[^"]*"', "", body)))
    return found


async def source_revisions(made: History, *names: str) -> list[str]:
    asked = "SELECT source_revision FROM asset_revisions WHERE id = %s"
    return [(await made.world.rows(asked, made.ids[name]))[0][0] for name in names]


async def test_nothing_reads_the_text_after_the_first_transaction(
    world: PurgeWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)
    asked = await source_revisions(made, "beta", "retag")
    before = await reads_of(world, tmp_path, made, asked)
    assert all(OLD in text for _, text in before[:2])  # `retag` never was current: no evidence
    with stopped(monkeypatch, "after_one"), pytest.raises(Stop):
        await made.remove("beta", "retag")
    assert await made.held(BETA)  # step 2 has not run
    gone = await reads_of(world, tmp_path, made, asked)
    never = await reads_of(world, tmp_path, made, ["no-such-revision"] * 2)
    assert gone == never
    assert not any(OLD in text for _, text in gone)
    await world.work()  # extract, relationships, index and code index again
    checked = await content_check.execute(
        world.settings, dry_run=True, allow_missing=False, allow_unknown=False
    )
    assert checked.counts.lost_sources == 0
    assert (await left(made))["revision_extractions"] == 1  # alpha's
    assert (await left(made))["relationship_evidence"] == 0
    held = [d for index in (await world.documents()).values() for d in index.values()]
    assert OLD not in repr(held)
    assert await made.held(BETA)  # a removed row's bytes are nobody's to delete but the removal's
    assert {each.content_hash for each in (await made.count()).earlier} >= {sha(BETA)}

    done = await run_again(made, "beta", "retag")
    assert len(done.removed) == 2
    assert not await made.held(BETA)
    await made.accounted()


async def run_again(made: History, *names: str) -> revisions_run.Removal:
    """The same command: its digest is not compared, what is left was decided."""
    return await made.remove(*names, expected="0" * 64)


# --- 3: stopped and run again --------------------------------------------------------------------


@pytest.mark.parametrize("seen", [None, "failed", "denied", "skipped", "other"])
@pytest.mark.parametrize("where", ["after_one", "in_two", "after_two"])
async def test_stopped_and_run_again(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, where: str, seen: str | None
) -> None:
    made = await history(world)
    ((revision,),) = await world.rows(
        "SELECT source_revision FROM asset_revisions WHERE id = %s", made.ids["beta"]
    )
    with stopped(monkeypatch, where), pytest.raises(Stop):
        await made.remove("beta", "retag")
    await made.accounted()
    if seen == "other":  # other bytes while the old hash stands: refused
        with pytest.raises(RevisionConflict):
            await made.observe(revision, "fetched", "other bytes")
    elif seen is not None:
        await made.observe(revision, seen)
        assert await made.row("beta") != ()
        assert (await made.row("beta"))[0] == "removed"
    await made.accounted()
    await run_again(made, "beta", "retag")
    for name in ("beta", "retag"):
        assert await made.row(name) == EMPTIED
    assert not await made.held(BETA)
    assert await left(made) == {
        **dict.fromkeys(await left(made), 0),
        "revision_extractions": 1,
    }  # alpha
    await made.accounted()


@pytest.mark.parametrize("where", ["after_one", "in_two", "after_two"])
async def test_the_source_returns_it_between_the_steps(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    made = await history(world)
    ((revision,),) = await world.rows(
        "SELECT source_revision FROM asset_revisions WHERE id = %s", made.ids["beta"]
    )
    with stopped(monkeypatch, where), pytest.raises(Stop):
        await made.remove("beta", "retag")
    # A fetch puts the bytes before it records them.
    await world.env.store.put(BETA.encode(), "text/markdown")
    await made.observe(revision, "fetched", BETA)
    assert (await made.row("beta"))[:2] == ("fetched", sha(BETA))
    await made.accounted()
    with pytest.raises(calc.Refused):  # it is another list now, or the bytes were just put
        await made.remove("beta", "retag", expected="0" * 64)
    assert (await made.row("beta"))[0] == "fetched"
    assert await made.held(BETA)


async def test_the_source_returns_it_while_the_blob_is_waited_for(world: PurgeWorld) -> None:
    made = await history(world)
    ((revision,),) = await world.rows(
        "SELECT source_revision FROM asset_revisions WHERE id = %s", made.ids["beta"]
    )
    given = await made.digest()
    async with await psycopg.AsyncConnection.connect(world.url) as holder:
        await holder.execute(
            "SELECT 1 FROM content_objects WHERE content_hash = %s FOR UPDATE", (sha(BETA),)
        )
        task = asyncio.create_task(made.remove("beta", "retag", expected=given))
        async with asyncio.timeout(60):
            while not await world.rows(
                "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND datname = current_database()"
            ):
                await asyncio.sleep(0.02)
        await made.observe(revision, "fetched", BETA)
        await holder.rollback()
    await task
    assert (await made.row("beta"))[:2] == ("fetched", sha(BETA))
    assert await made.held(BETA)  # the reference was looked for again under the lock
    await made.accounted()


async def test_a_store_that_does_not_answer(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)

    async def unanswered(*_: Any) -> None:
        raise ContentStoreUnavailable

    with monkeypatch.context() as patch:
        patch.setattr(S3ContentStore, "delete", unanswered)
        with pytest.raises(ContentStoreUnavailable):
            await made.remove("beta", "retag")
    listed = {each.id: calc.state_of(each) for each in (await made.count()).earlier}
    assert listed[made.ids["beta"]] == "removing"
    assert await made.held(BETA)
    await made.accounted()
    await run_again(made, "beta", "retag")
    assert not await made.held(BETA)


# --- 4: refused, with nothing changed ------------------------------------------------------------


async def refused(world: PurgeWorld, code: str, call: Any) -> calc.Refused:
    before = await world.everything()
    with pytest.raises(calc.Refused) as raised:
        await call()
    assert raised.value.code == code
    assert await world.everything() == before
    return raised.value


async def test_the_current_revision(world: PurgeWorld) -> None:
    made = await history(world)
    given = await made.digest()
    await refused(world, "current_revision", lambda: made.remove("gamma", expected=given))
    await refused(world, "current_revision", lambda: made.remove("alpha", "gamma", expected=given))


async def test_one_that_became_current_while_the_locks_were_waited_for(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)
    given = await made.digest()
    real = catalog.hold

    async def hold(conn: Any, *args: Any) -> Any:
        await world.rows(
            "UPDATE assets SET current_revision_id = %s WHERE id = %s",
            made.ids["alpha"],
            made.asset,
        )
        return await real(conn, *args)

    monkeypatch.setattr(catalog, "hold", hold)
    with pytest.raises(calc.Refused) as raised:
        await made.remove("alpha", expected=given)
    assert raised.value.code == "current_revision"
    assert (await made.row("alpha"))[0] == "fetched"


async def test_a_copy_put_today(world: PurgeWorld) -> None:
    made = await history(world, aged=False)
    given = await made.digest()
    found = await refused(world, "too_young", lambda: made.remove("beta", expected=given))
    assert found.until is not None


async def test_a_digest_of_an_older_list(world: PurgeWorld) -> None:
    made = await history(world)
    given = await made.digest()
    world.put(ITEM, "# Heading\n\nA later text.\n")
    await world.settle()
    await world.expire()
    await refused(world, "changed", lambda: made.remove("beta", expected=given))
    await refused(world, "changed", lambda: made.remove(expected=given))


async def test_an_id_of_another_item_and_too_many(world: PurgeWorld) -> None:
    made = await history(world)
    ((other,),) = await world.rows(
        "SELECT current_revision_id FROM assets WHERE id = %s", await world.id_of(SIBLING)
    )
    given = await made.digest()

    async def named(ids: list[UUID]) -> Any:
        return await revisions_run.remove(world.settings, HOLD_SRC, ITEM, ids, given)

    await refused(world, "unknown_revision", lambda: named([UUID(str(other))]))
    await refused(world, "too_many", lambda: named([uuid4() for _ in range(101)]))
    await refused(
        world,
        "unknown_item",
        lambda: revisions_run.count(world.settings, HOLD_SRC, "no-such-item"),
    )
    await refused(
        world, "unknown_source", lambda: revisions_run.count(world.settings, "no-such", ITEM)
    )


# --- 5: the source reports it again --------------------------------------------------------------


async def test_a_removed_revision_that_the_source_reports_again(world: PurgeWorld) -> None:
    made = await history(world)
    await made.remove()
    await world.settle()  # the source does not report it: nothing comes back
    assert await made.row("beta") == EMPTIED
    assert not await made.held(BETA)
    world.put(ITEM, BETA)
    await world.settle()
    assert (await made.row("beta"))[:2] == ("fetched", sha(BETA))
    ((current,),) = await world.rows(
        "SELECT current_revision_id FROM assets WHERE id = %s", made.asset
    )
    assert UUID(str(current)) == made.ids["beta"]
    assert await made.held(BETA)
    assert await made.row("retag") == EMPTIED
    await made.accounted()
    assert RETAG  # the other source revision stays removed


# --- 6: nothing else goes ------------------------------------------------------------------------


async def test_without_a_retention_window_only_the_named_goes(world: PurgeWorld) -> None:
    made = await history(world)
    orphan = await world.env.store.put(b"an orphan of another run", "text/plain")
    await world.expire()
    world.fields["purge_retention_seconds"] = None
    await made.remove("beta", "retag")
    assert orphan.content_hash in made.blobs()
    assert await made.held(ALPHA)
    assert not await made.held(BETA)


# --- after step 1: the record, and no refusal ---------------------------------------------------


def records(caplog: pytest.LogCaptureFixture, message: str) -> list[Any]:
    return [each.__dict__["fields"] for each in caplog.records if each.getMessage() == message]


async def test_a_run_that_stops_has_recorded_what_it_removed(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    made = await history(world)
    digest = await made.digest()
    second = max(sha(ALPHA), sha(BETA))  # step 2 takes the blobs in the order of their hashes
    real = content_purge.purge_blob

    async def gone(conn: Any, store: Any, content_hash: str, before: Any) -> bool:
        if content_hash == second:
            raise ContentStoreUnavailable
        return await real(conn, store, content_hash, before)

    caplog.set_level(logging.INFO, logger="brain.operations.revisions")
    with monkeypatch.context() as patch:
        patch.setattr(content_purge, "purge_blob", gone)
        with pytest.raises(ContentStoreUnavailable):
            await revisions_run.remove(
                world.settings, HOLD_SRC, ITEM, None, digest, operator="synthetic-operator"
            )
    (record,) = records(caplog, "revisions_removing")
    assert set(record["revision_ids"]) == {str(each) for each in made.earlier}
    assert (record["operator"], record["source_id"]) == (
        "synthetic-operator",
        str(world.source()),
    )
    assert record["asset_id"] == str(made.asset)
    assert records(caplog, "revisions_removed") == []


async def test_a_lock_that_is_not_given_after_step_one_is_not_a_refusal(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)
    digest = await made.digest()
    monkeypatch.setenv("PGOPTIONS", "-c lock_timeout=500")
    async with await psycopg.AsyncConnection.connect(world.url) as holder:
        await holder.execute(
            "SELECT 1 FROM content_objects WHERE content_hash = %s FOR UPDATE", (sha(BETA),)
        )
        done = await made.remove("beta", "retag", expected=digest)
    assert list(done.removed) == []
    assert set(done.unfinished) == {made.ids["beta"], made.ids["retag"]}
    assert (await made.row("beta"))[0] == "removed"
    assert await made.held(BETA)
    await run_again(made, "beta", "retag")
    assert not await made.held(BETA)


async def test_a_revision_that_the_index_still_serves_waits(world: PurgeWorld) -> None:
    made = await history(world)
    world.put(ITEM, "# Heading\n\nThe delta text, which the index has not taken.\n")
    await world.hold.rig.sync()  # no job of the index
    digest = await made.digest()
    await refused(world, "index_behind", lambda: made.remove("gamma", expected=digest))
    assert (await made.row("gamma"))[0] == "fetched"
