"""Queueing a sync and removing a source through the console (M13-6 criteria 11 and 12). The real
queue and the real sync job, a real directory. Synthetic data only."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core import engine, jobs, scheduler, source_secrets
from brain.core.engine_env import Env
from brain.core.principals import Subject, parse_principal
from brain.core.source_secret_names_policy import temporary_name
from brain.operations import console_reads
from brain.permissions import evaluator
from brain.testing.fake_content_store import FakeContentStore
from tests.operations.console_support import ActiveConnections
from tests.operations.console_write_support import ENTERED, NOW, Bench, BlockedCall, until
from tests.operations.support import job
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio
LEFT = "credentials_left"


async def queue(bench: Bench) -> list[tuple[Any, ...]]:
    return await bench.rows("SELECT kind, state, payload FROM jobs ORDER BY created_at, id")


async def work_one(bench: Bench) -> None:
    """The real worker's steps for the next due job, with the engine's own handler."""
    connect = ActiveConnections(bench.url)
    env = Env(bench.settings, connect, FakeContentStore(connect), lambda: NOW)
    leased = await jobs.lease(bench.conn, "worker", ["sync"], 60, clock=lambda: NOW)
    assert leased is not None
    await engine.handlers(env)[leased.kind](leased)
    await jobs.complete(bench.conn, leased, clock=lambda: NOW)


async def seen(bench: Bench) -> int:
    """How many of the bench's items a reader sees at a new decision."""
    rows = await bench.rows("SELECT id, source_id FROM assets")
    reader = Subject("user", "reader", [parse_principal(f"{bench.type}:group/readers")])
    found = await evaluator.visible(
        bench.conn,
        reader,
        scope(*{each[1] for each in rows}, principals=reader),
        [each[0] for each in rows],
        freshness=evaluator.freshness_from_settings(bench.settings),
        clock=lambda: NOW,
    )
    return len(found)


def fill(bench: Bench) -> None:
    group = f"{bench.type}:group/readers"
    bench.backend.add("one", "docs/one.txt", b"synthetic", principals=[group])
    bench.connector.clock = lambda: NOW
    # a clock that stands: a second read would be taken for a kept answer (M12-104)
    bench.backend.at_one_moment = True


# --- criterion 11: sync ---------------------------------------------------------------------------


async def test_a_queued_sync_is_run_by_the_worker_and_is_queued_once(bench: Bench) -> None:
    fill(bench)
    source = await bench.ready("wiki", on=True)
    assert (await bench.post(source, "sync"))["queued"] is True
    assert (await bench.post(source, "sync"))["queued"] is False
    assert await queue(bench) == [("sync", "queued", {"source_id": source["id"]})]
    await work_one(bench)
    found = await bench.detail(source)
    assert (found["last_sync"]["kind"], found["last_sync"]["status"]) == ("backfill", "succeeded")
    assert await seen(bench) == 1
    assert (await bench.post(source, "sync"))["queued"] is True  # the first has ended
    # Off and on: the content is invisible at the first decision after the switch.
    assert (await bench.post(source, "disable"))["source"]["state"] == "off"
    assert await seen(bench) == 0
    await bench.post(await bench.detail(source), "enable")
    assert await seen(bench) == 1
    await bench.ok("DELETE", f"/{source['id']}")
    assert await seen(bench) == 0


async def test_two_requests_at_once_queue_one_sync(bench: Bench) -> None:
    source = await bench.ready("wiki", on=True)
    answers = await asyncio.gather(*(bench.post(source, "sync") for _ in range(2)))
    assert sorted(each["queued"] for each in answers) == [False, True]
    assert len(await queue(bench)) == 1


@pytest.mark.parametrize(
    ("state", "due", "queued"),
    [
        ("running", -1, True),
        ("failed", 1, True),
        ("failed", -1, False),
        ("failed", 0, False),
        ("queued", 1, True),
        ("succeeded", -1, True),
        ("dead", -1, True),
    ],
)
async def test_only_a_due_sync_of_this_source_counts_as_waiting(
    bench: Bench, state: str, due: int, queued: bool
) -> None:
    source = await bench.ready("wiki", on=True)
    other = {"source_id": str(uuid4())}
    past = NOW - timedelta(minutes=9)
    await job(bench.conn, "sync", "queued", past, key="other", payload=other)
    mine = {"source_id": source["id"]}
    await job(bench.conn, "reconcile", "queued", past, key="kind", payload=mine)
    at = NOW + timedelta(minutes=due)
    await job(bench.conn, "sync", state, at, key="mine", payload=mine)
    assert (await bench.post(source, "sync"))["queued"] is queued
    assert len(await queue(bench)) == 3 + queued


LATER, FAILED_AT = NOW + timedelta(hours=3), NOW - timedelta(minutes=5)


async def limited(bench: Bench, on: bool = True, **changes: Any) -> dict[str, Any]:
    """A source, last changed an hour before its sync failed at a rate limit until ``LATER``."""
    source: dict[str, Any] = await bench.ready("wiki", on=on)
    await stamp(bench, "sources", "updated_at", FAILED_AT - timedelta(hours=1))
    await stamp(bench, "source_secret_bindings", "bound_at", FAILED_AT - timedelta(hours=1))
    payload = {"source_id": source["id"]}
    given: dict[str, Any] = {"kind": "sync", "last_error": "RateLimited", "payload": payload}
    given |= changes
    kind = given.pop("kind")
    await job(bench.conn, kind, "failed", LATER, key="mine", created_at=FAILED_AT, **given)
    return source


async def stamp(bench: Bench, table: str, column: str, at: datetime) -> None:
    await bench.rows(f"UPDATE {table} SET {column} = %s", at)


async def test_a_sync_that_waits_for_the_end_of_a_rate_limit_is_waiting(bench: Bench) -> None:
    """M05-21 criterion 3. Mutation: count only a due job."""
    source = await limited(bench)
    before = await bench.everything()
    answers = await asyncio.gather(*(bench.post(source, "sync") for _ in range(10)))
    assert [each["queued"] for each in answers] == [False] * 10
    assert await bench.everything() == before


@pytest.mark.parametrize(
    "changes",
    [
        {"payload": {"source_id": str(uuid4())}},
        {"kind": "reconcile"},
        {"last_error": "ConnectorError"},
        {"last_error": None},
    ],
    ids=["another source's", "a reconcile", "another error", "no error"],
)
async def test_no_other_waiting_job_counts(bench: Bench, changes: dict[str, Any]) -> None:
    """Mutation: count a later retry after any error."""
    source = await limited(bench, **changes)
    assert (await bench.post(source, "sync"))["queued"] is True


@pytest.mark.parametrize("act", ["edit", "approve"])
@pytest.mark.parametrize("later", [True, False])
async def test_a_change_of_the_source_after_the_limit_queues_a_sync(
    bench: Bench, act: str, later: bool
) -> None:
    """The act of the operator moves its time; then the times are set, so that no clock of the host
    decides. Mutations: ignore ``updated_at``; ignore ``bound_at``; take an earlier change."""
    source = await limited(bench)
    table, column = {
        "edit": ("sources", "updated_at"),
        "approve": ("source_secret_bindings", "bound_at"),
    }[act]
    [(before,)] = await bench.rows(f"SELECT {column} FROM {table}")
    if act == "edit":
        await bench.edited(await bench.detail(source), ENTERED, schedule="0 4 * * *")
    else:
        await bench.approve(await bench.detail(source))
    [(after,)] = await bench.rows(f"SELECT {column} FROM {table}")
    assert after > before
    await stamp(bench, table, column, FAILED_AT + timedelta(minutes=1 if later else -1))
    assert (await bench.post(source, "sync"))["queued"] is later
    if later:  # the new one waits now
        assert (await bench.post(source, "sync"))["queued"] is False
    assert len(await queue(bench)) == 1 + later


async def test_the_worker_s_own_failure_at_a_rate_limit_is_waiting(bench: Bench) -> None:
    source = await bench.ready("wiki", on=True)
    await bench.post(source, "sync")
    leased = await jobs.lease(bench.conn, "worker", ["sync"], 60, clock=lambda: NOW)
    assert leased is not None
    await jobs.fail(bench.conn, leased, "RateLimited", clock=lambda: NOW, retry_after=3600)
    await stamp(bench, "sources", "updated_at", FAILED_AT)
    await stamp(bench, "source_secret_bindings", "bound_at", FAILED_AT)
    assert (await bench.post(source, "sync"))["queued"] is False


async def test_a_due_sync_of_the_scheduler_counts_as_waiting(bench: Bench) -> None:
    source = await bench.add("wiki", {}, schedule="* * * * *")
    await bench.post(source, "enable")
    freshness = evaluator.freshness_from_settings(bench.settings)
    await scheduler.tick(bench.conn, NOW.astimezone(UTC), freshness)
    assert (await bench.post(source, "sync"))["queued"] is False
    assert len(await queue(bench)) == 1


async def test_a_source_that_is_off_queues_nothing(bench: Bench) -> None:
    source = await bench.ready("wiki")
    path = f"/{source['id']}/sync"
    assert await bench.refused("POST", path, {}) == (409, "not_on", None)
    await bench.post(source, "enable")
    await bench.post(source, "disable")
    assert await bench.refused("POST", path, {}) == (409, "not_on", None)


# --- criterion 12: remove -------------------------------------------------------------------------


async def removed(bench: Bench, source: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = (await bench.ok("DELETE", f"/{source['id']}"))["source"]
    assert found["state"] == "removed"
    return found


def temporary(bench: Bench, source: dict[str, Any]) -> str:
    name = temporary_name(UUID(source["id"]), "a" * 32)
    (bench.entered / name).write_text("part")
    return name


async def test_a_removal_takes_the_sources_own_files_and_no_other(bench: Bench) -> None:
    source, other = await bench.ready("wiki", on=True), await bench.ready("other")
    temporary(bench, source)
    kept = temporary(bench, other)
    assert (await removed(bench, source))[LEFT] is False
    assert bench.files() == sorted([kept, bench.file(other).name])
    rows = "SELECT enabled, removed_at IS NOT NULL FROM sources WHERE name = 'wiki'"
    assert await bench.rows(rows) == [(False, True)]
    assert await bench.rows("SELECT source_id FROM source_secret_bindings") == [
        (UUID(other["id"]),)
    ]
    before = await bench.rows("SELECT * FROM sources ORDER BY id")
    assert (await removed(bench, source))[LEFT] is False
    assert await bench.rows("SELECT * FROM sources ORDER BY id") == before


async def test_no_file_goes_before_the_commit(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", on=True)
    await bench.rows(
        "CREATE FUNCTION fail() RETURNS trigger LANGUAGE plpgsql AS "
        "$$BEGIN RAISE EXCEPTION 'synthetic'; END$$"
    )
    await bench.rows(  # at the commit, after every statement of the removal
        "CREATE CONSTRAINT TRIGGER fail AFTER UPDATE ON sources "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail()"
    )
    calls: list[Any] = []
    monkeypatch.setattr(source_secrets, "delete_all", lambda *a: calls.append(a))
    response = await bench.send("DELETE", f"/{source['id']}")
    assert response.status_code == 503
    assert calls == []
    assert bench.file(source).exists()
    assert (await bench.detail(source))["state"] == "on"


@pytest.mark.parametrize("fault", ["unlink", "a directory at the name", "unreadable", "missing"])
async def test_what_is_left_is_said_and_goes_with_the_next_request(
    bench: Bench, fault: str
) -> None:
    source = await bench.ready("wiki")
    used = bench
    with pytest.MonkeyPatch.context() as patched:
        if fault == "a directory at the name":
            bench.file(source).unlink()
            bench.file(source).mkdir()
        elif fault == "missing":
            used = bench.rebuilt(source_secrets_dir=bench.entered / "absent")
        else:

            def refuse(*_: Any, **__: Any) -> Any:
                raise PermissionError("synthetic")

            patched.setattr(os, "unlink" if fault == "unlink" else "listdir", refuse)
        assert (await removed(used, source))[LEFT] is True
    assert await bench.rows("SELECT * FROM source_secret_bindings") == []
    if fault == "a directory at the name":
        bench.file(source).rmdir()
    assert (await removed(bench, source))[LEFT] is False
    assert bench.files() == []


async def test_a_removal_that_hangs_is_answered_and_says_that_files_may_be_left(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki")
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 0.3)
    blocked = BlockedCall(monkeypatch, "unlink")
    try:
        assert (await removed(bench, source))[LEFT] is True
    finally:
        blocked.release()
    await until(lambda: not blocked.threads[0].is_alive())
    assert (await removed(bench, source))[LEFT] is False


async def test_a_later_listing_does_not_overrule_the_removal(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal's last flush fails: the listing after it finds nothing, and says nothing."""
    source = await bench.ready("wiki")
    real = source_secrets.delete_all

    def late(*args: Any) -> int:
        real(*args)
        raise source_secrets.SourceSecretsUnavailable("synthetic")

    monkeypatch.setattr(source_secrets, "delete_all", late)
    assert (await removed(bench, source))[LEFT] is True
    assert bench.files() == []


async def test_without_a_directory_nothing_is_left(bench: Bench) -> None:
    source = await bench.add("wiki", ENTERED)
    unset = bench.rebuilt(source_secrets_dir=None)
    assert (await removed(unset, source))[LEFT] is False
    assert datetime.fromisoformat((await bench.detail(source))["removed_at"]) is not None
