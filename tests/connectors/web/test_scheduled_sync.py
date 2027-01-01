"""M04-5 criteria 5 to 7: scheduled sync and reconcile of a web source against a local static
server, through the real worker, PostgreSQL and the object store (M04-12's composition root).

The server is ``StaticServer`` on ``127.0.0.1``; the settings hold one ``fetch_allow`` entry for
the source, its host, its port and ``127.0.0.1/32``, and nothing else is reachable. Every wait is
a bounded poll. Synthetic pages only.

Criteria 4 and 5 of M12-47 are here too: an exclude rule without a port, on a source whose pages are
visible already and on the source's own seed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.connectors.web import identity_policy
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api, db, engine_source, item_reads, item_writes, job_types
from brain.core.catalog import snapshot
from brain.core.engine_counts import Counts
from brain.core.engine_env import Env
from brain.core.s3_content_store import S3ContentStore
from brain.operations import dry_run
from tests.worker.support import until

from .crawl_support import Page, redirect, status
from .sync_support import (
    FAR_OFF,
    PAGES,
    Rig,
    body_of,
    home,
    only,
    registered_web,
    rig,
    rows,
    worker,
)
from .test_scheduled_partial import reconfigure

pytestmark = pytest.mark.anyio


def ident(path: str, server_base: str) -> str:
    parsed = normalise(f"{server_base}{path}")
    assert isinstance(parsed, WebUrl)
    return identity_policy.external_id(parsed)


async def first_pass(r: Rig) -> tuple[Any, ...]:
    """The first scheduled sync, with no manual enqueue: only the schedules are set. The far-off
    reconcile schedule of criterion 5 has a previous time, so the job of that time is queued first
    with a far ``run_after``: the scheduler finds it and no reconcile runs."""
    await r.hold_reconcile(FAR_OFF)
    await r.schedule(sync=r.next_cron(), reconcile=FAR_OFF)

    async def done() -> bool:
        return bool(await r.runs("backfill", "incremental"))

    await until(done, 90.0)
    return only(await r.runs("backfill", "incremental"))


def ids(r: Rig, *names: str) -> dict[str, str]:
    return {name: ident("/" if name == "" else f"/{name}", r.server.base) for name in names}


async def test_first_scheduled_pass(tmp_path: Path) -> None:
    with registered_web():
        async with rig(tmp_path) as r, worker(r.settings):
            run = await first_pass(r)
            assert run[1] == "succeeded", run[4]
            assert await r.runs("reconcile") == []
            assert (await r.coverage_total()) == (9, 9, 0)
            names = ("", *PAGES)
            found = ids(r, *names)
            assets = await r.assets()
            assert set(assets) == set(found.values())
            for name, external_id in found.items():
                asset = assets[external_id]
                path = "/" if name == "" else f"/{name}"
                served = r.server.page(path)
                assert served is not None
                assert asset["deleted"] is False
                assert asset["url"] == r.url_of(path)
                assert await r.content(asset["hash"]) == served.body
                assert asset["evidence"] == ("known", ("public",))
                kinds = [kind for kind, _ in await r.changes(external_id)]
                assert kinds == ["added"]
            shown = await r.visible()
            assert sorted(v.canonical_url or "" for v in shown) == sorted(
                r.url_of("/" if n == "" else f"/{n}") for n in names
            )
            started, finished = run[2].timestamp() - 0.05, run[3].timestamp() + 0.05
            log = [q for q in r.server.log() if started <= q.at <= finished]
            assert log[0].path == "/robots.txt"
            assert sorted(q.path for q in log[1:]) == sorted(
                "/" if n == "" else f"/{n}" for n in names
            )
            assert {q.host for q in log} == {f"127.0.0.1:{r.server.port}"}
            assert {q.method for q in log} == {"GET"}


def second_site(r: Rig, *, flaky: int) -> None:
    """The site of pass 2: ``/a`` changes, ``/gone`` is 404 and ``/locked`` 403 while still linked,
    ``/moved`` redirects to the new ``/moved-to``, ``/b`` is linked from nowhere and ``/flaky``
    answers ``flaky``."""
    server = r.server
    server.put("/a", body_of("a", 2))
    server.put("/gone", status(404))
    server.put("/locked", status(403))
    server.put("/moved", redirect("/moved-to"))
    server.put("/moved-to", body_of("moved-to"))
    if flaky != 200:
        server.put("/flaky", status(flaky))
    server.put("/", home("a", "c", "d", "gone", "locked", "moved", "moved-to", "flaky"))


async def live(r: Rig) -> set[str]:
    return {
        external_id for external_id, asset in (await r.assets()).items() if not asset["deleted"]
    }


async def test_second_pass_changes_and_deletions(tmp_path: Path) -> None:
    with registered_web():
        async with rig(tmp_path) as r, worker(r.settings):
            await first_pass(r)
            before = await r.assets()
            a, gone, locked, moved, moved_to, b, flaky = ids(
                r, "a", "gone", "locked", "moved", "moved-to", "b", "flaky"
            ).values()
            c, d = ids(r, "c", "d").values()
            second_site(r, flaky=200)
            r.server.put("/d", body_of("c"))  # ``/d`` now duplicates ``/c``, linked before it
            await r.sync_once()
            after = await r.assets()
            assert after[a]["revision"] != before[a]["revision"]
            assert await r.content(after[a]["hash"]) == body_of("a", 2).body
            assert (await r.changes(a))[-1][0] == "changed"
            assert after[gone]["deleted"] is True
            assert (await r.changes(gone))[-1][0] == "deleted"
            assert after[locked]["deleted"] is True
            assert (await r.changes(locked))[-1][0] == "deleted"
            assert after[moved]["deleted"] is True
            assert after[moved_to]["deleted"] is False
            assert (await r.changes(moved_to)) == [("added", after[moved_to]["revision"])]
            assert after[flaky]["revision"] == before[flaky]["revision"]
            # The read path's own query no longer shows what the source deleted.
            urls = {v.canonical_url for v in await r.visible()}
            assert r.url_of("/gone") not in urls
            assert r.url_of("/locked") not in urls
            assert r.url_of("/moved") not in urls
            assert r.url_of("/moved-to") in urls
            # /b is linked from nowhere: the sync does not see it, reconcile deletes it.
            assert after[b]["deleted"] is False
            await r.reconcile_once()
            assert (await r.assets())[b]["deleted"] is True
            assert (await r.changes(b))[-1][0] == "deleted"
            assert (await r.assets())[flaky]["deleted"] is False
            # The duplicate pair ends with one live asset, the first URL in crawl order.
            last = await r.assets()
            pair = [key for key in (c, d) if not last[key]["deleted"]]
            assert pair == [c]
            same = [k for k, v in last.items() if not v["deleted"] and v["hash"] == last[c]["hash"]]
            assert same == [c]


async def test_incomplete_pass_deletes_nothing(tmp_path: Path) -> None:
    with registered_web():
        async with rig(tmp_path) as r, worker(r.settings):
            await first_pass(r)
            before = await r.assets()
            b, flaky, gone = ids(r, "b", "flaky", "gone").values()
            second_site(r, flaky=503)
            await r.sync_once()
            after = await r.assets()
            assert after[gone]["deleted"] is True  # a still-linked 404 is seen by the sync
            assert after[flaky]["deleted"] is False
            assert after[flaky]["revision"] == before[flaky]["revision"]
            assert after[b]["deleted"] is False
            live_before = await live(r)
            run = await r.reconcile_once(expect="failed")
            assert run[4]["error_class"] == "CrawlIncomplete"
            assert await live(r) == live_before
            assert (await r.assets())[b]["deleted"] is False
            assert (await r.assets())[flaky]["revision"] == before[flaky]["revision"]


async def test_recovery_lets_reconcile_delete_and_restore(tmp_path: Path) -> None:
    with registered_web():
        async with rig(tmp_path) as r, worker(r.settings):
            await first_pass(r)
            before = await r.assets()
            b, flaky, locked = ids(r, "b", "flaky", "locked").values()
            second_site(r, flaky=503)
            await r.sync_once()
            await r.reconcile_once(expect="failed")
            assert (await r.assets())[b]["deleted"] is False
            r.server.put("/flaky", body_of("flaky"))  # the page recovers
            await r.sync_once()
            await r.reconcile_once()
            after = await r.assets()
            assert after[b]["deleted"] is True
            assert after[flaky]["deleted"] is False
            assert after[flaky]["revision"] == before[flaky]["revision"]
            assert after[locked]["deleted"] is True
            r.server.put("/locked", body_of("locked"))  # answers 200 again
            await r.sync_once()
            restored = (await r.assets())[locked]
            assert restored["deleted"] is False
            assert restored["evidence"] == ("known", ("public",))
            assert (await r.changes(locked))[-1][0] == "restored"
            assert r.url_of("/locked") in {v.canonical_url for v in await r.visible()}


async def test_batch_above_sync_batch_size_fails_closed(tmp_path: Path) -> None:
    """``batch_pages`` 3 against ``BRAIN_SYNC_BATCH_SIZE`` 2: the batch is refused whole."""
    with registered_web():
        async with rig(tmp_path, sync_batch_size=2) as r, worker(r.settings):
            await r.schedule(sync=r.next_cron())

            async def done() -> bool:
                return bool(await r.runs("backfill", "incremental"))

            await until(done, 90.0)
            run = (await r.runs("backfill", "incremental"))[0]
            assert run[1] == "failed"
            assert run[4]["error_class"] == "BatchTooLarge"
            assert await r.assets() == {}
            checkpoint = await rows(
                r.url, "SELECT checkpoint FROM sync_checkpoints WHERE source_id = %s", r.source.id
            )
            assert all(row[0] is None for row in checkpoint)


def shut_site() -> dict[str, Page]:
    names = ("open", "shut/a", "shut/b")
    return {"/": home(*names)} | {f"/{name}": body_of(name) for name in names}


async def shown_paths(r: Rig) -> set[str]:
    return {(v.canonical_url or "").removeprefix(r.server.base) for v in await r.visible()}


async def read_as_the_engine(r: Rig, external_id: str, path: str) -> str:
    """The engine's own read of one item's permissions, recorded as a sync or reconcile does."""
    database = db.Database(r.settings)
    await database.open()
    try:
        store = S3ContentStore(r.settings, database.connection)
        env = Env(r.settings, database.connection, store, job_types.utc_now)
        loaded = await engine_source.load_source(env, r.source.id)
        assert loaded is not None
        read = await item_reads.read_permissions(
            engine_source.connector_for(loaded.row),
            await engine_source.source_for(loaded, r.settings),
            connector_api.ItemRef(external_id, path, None),
            env.clock,
        )
        async with database.connection() as conn, conn.transaction():
            state = await snapshot.lock_asset(conn, r.source.id, external_id)
            assert state is not None
            await item_writes.record_read(conn, state.id, read, Counts())
        return read.status
    finally:
        await database.close()


async def test_a_rule_without_a_port_shuts_out_pages_that_were_visible(tmp_path: Path) -> None:
    """Criterion 4 of M12-47. The server's port is never the default one."""
    with registered_web():
        async with rig(tmp_path, pages=shut_site()) as r, worker(r.settings):
            await r.sync_once()
            a, b, still = ids(r, "shut/a", "shut/b", "open").values()
            assert await shown_paths(r) == {"/", "/open", "/shut/a", "/shut/b"}
            before = {name: await r.changes(name) for name in (a, b)}
            await reconfigure(r, exclude=[{"path_prefix": "/shut/"}])
            asked = len(r.server.log())
            # A sync neither asks for the pages nor reports them, so it leaves them as they are.
            await r.sync_once()
            assert "/open" in {q.path for q in r.server.log()[asked:]}
            assert {name: await r.changes(name) for name in (a, b)} == before
            assert await shown_paths(r) == {"/", "/open", "/shut/a", "/shut/b"}
            # A read of the permissions hides a page before any reconcile.
            assert await read_as_the_engine(r, a, "127.0.0.1/shut/a") == item_reads.UNKNOWN
            assert await shown_paths(r) == {"/", "/open", "/shut/b"}
            await r.reconcile_once()
            assert await shown_paths(r) == {"/", "/open"}
            after = await r.assets()
            assert [after[name]["deleted"] for name in (a, b, still)] == [True, True, False]
            assert not {q.path for q in r.server.log()[asked:]} & {"/shut/a", "/shut/b"}


async def test_a_stored_rule_that_covers_the_seed_fails_every_run_and_deletes_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """Criterion 5 of M12-47: the row is stored as it was before the upgrade, with no check."""
    canary = "LEAK-CANARY-EXCLUDE"
    caplog.set_level(logging.DEBUG)
    with registered_web():
        async with rig(tmp_path, pages=shut_site()) as r, worker(r.settings):
            await r.sync_once()
            before = await r.assets()
            rules = [{"host": "127.0.0.1"}, {"path_prefix": f"/{canary}/"}]
            await reconfigure(r, exclude=rules)
            asked = len(r.server.log())
            for run in (
                await r.sync_once(expect="failed"),
                await r.reconcile_once(expect="failed"),
            ):
                assert run[4]["error_class"] == "WebConfigError"
                assert canary not in str(run)
            assert len(r.server.log()) == asked
            assert await r.assets() == before
            assert not any(asset["deleted"] for asset in before.values())
            async with await psycopg.AsyncConnection.connect(r.url) as conn:
                found = await conn.execute("SELECT last_error FROM jobs WHERE state <> 'succeeded'")
                errors = await found.fetchall()
            assert errors
            assert canary not in str(errors)
            # The dry run is where an operator sees it before the next job.
            database = db.Database(r.settings)
            await database.open()
            try:
                report = await dry_run.dry_run(database.connection, r.settings, r.source.name)
            finally:
                await database.close()
            assert not report.passed
            assert (report.failed_call, report.failed_code) == ("discover", "settings-refused")
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    captured = capsys.readouterr()
    for text in (logged, captured.out):
        assert "WebConfigError" in text
        assert canary not in text
        assert "entry 1 is invalid" not in text
    assert canary not in captured.err
