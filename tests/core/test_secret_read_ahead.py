"""The credentials of a job are read before it starts and belong to the settings it started with
(``docs/work/M12-66.md`` criteria 3, 4 and 6). The races are held at the read of the file and at the
start of the run, with nothing left to time. Real PostgreSQL and files. Synthetic data only."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from brain.core import engine_source, secret_ahead
from brain.core.catalog import runs, source_removal
from brain.core.engine_errors import SourceChanging
from brain.core.log import JsonFormatter
from brain.core.single_thread import SingleThread
from tests.core.engine_support import Pause, Rig
from tests.core.secret_binding_support import unbind
from tests.core.secret_hang_support import (
    HANDLERS,
    NEW,
    NEW_URL,
    OLD,
    OLD_URL,
    REFUSED,
    Held,
    approved,
    asker,
    asking_rig,
    run,
    write,
)

pytestmark = pytest.mark.anyio
KINDS = tuple(HANDLERS)
FIRST_CALL = {"sync": "changes", "reconcile": "discover"}
THIRD_URL = "https://third.invalid/api"


@pytest.fixture
async def rig(engine_url: str, tmp_path: Path) -> AsyncIterator[Rig]:
    """Its source is bound to ``placed`` and was synced once, so a reconcile finds nothing to fetch
    and asks for both items in one ``permissions_of``."""
    async with asking_rig(engine_url, tmp_path) as made:
        await approved(made, "placed")
        await run(made, "sync")
        asker(made).asked.clear()
        yield made


def placed(rig: Rig) -> Path:
    return rig.settings.secrets_dir / "placed"


async def edited(rig: Rig, url: str = NEW_URL, value: str = NEW) -> None:
    """The operator's three steps: new settings, the approval, and then the new credential."""
    await approved(rig, "placed", url=url)
    write(placed(rig), value)


async def off(rig: Rig) -> None:
    await rig.rows("UPDATE sources SET enabled = false, updated_at = now()")


async def removed(rig: Rig) -> None:
    async with rig.pool.connection() as conn, conn.transaction():
        await source_removal.remove(conn, rig.source_id)
    placed(rig).unlink()


async def held_job(rig: Rig, kind: str, held: Held, *between: Callable[[], Awaitable[Any]]) -> None:
    """A job whose reads are held; at each hold one of ``between`` runs, then the read goes on."""
    task = asyncio.create_task(run(rig, kind))
    try:
        for step in between:
            await held.arrived()
            held.reached.clear()
            await step()
            held.release_one()
    finally:
        held.release()
    await task


def calls(rig: Rig) -> list[str]:
    return [call for call, _, _ in asker(rig).asked]


def got(rig: Rig) -> set[tuple[str, str]]:
    return {(url, value) for _, url, value in asker(rig).asked}


# --- criterion 4: the old address never gets the new credential --------------------------------


@pytest.mark.parametrize("kind", KINDS)
async def test_an_edit_while_the_files_are_read_gives_the_new_address_and_credential(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    held = Held().reads(monkeypatch, "read_secret_file")
    await held_job(rig, kind, held, lambda: edited(rig))
    assert got(rig) == {(NEW_URL, NEW)}
    assert len(held.threads) == 2  # both reads found the new credential
    assert [status for _, status, _ in await rig.runs()] == ["succeeded", "succeeded"]


@pytest.mark.parametrize("kind", KINDS)
async def test_an_edit_while_the_run_is_opened_leaves_the_old_address_and_credential(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    pause = Pause()
    real = runs.start

    async def start(*args: Any, **kwargs: Any) -> Any:
        await pause()
        return await real(*args, **kwargs)

    monkeypatch.setattr(runs, "start", start)
    task = asyncio.create_task(run(rig, kind))
    await asyncio.wait_for(pause.reached.wait(), 10)
    await edited(rig)
    pause.release()
    await task
    assert got(rig) == {(OLD_URL, OLD)}
    await run(rig, kind)
    assert asker(rig).asked[-1][1:] == (NEW_URL, NEW)


@pytest.mark.parametrize("kind", KINDS)
async def test_an_edit_that_is_taken_back_leaves_no_credential_of_its_own(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The file is read while the source has the new address. Then the old settings, approval and
    credential are back before the job looks again: equal in every word, and not the same."""
    after = Held(late=True).reads(monkeypatch, "read_secret_file")
    before = Held().reads(monkeypatch, "read_secret_file")
    task = asyncio.create_task(run(rig, kind))
    try:
        await before.arrived()
        await edited(rig)
        before.release()
        await after.arrived()
        await edited(rig, OLD_URL, OLD)
    finally:
        before.release()
        after.release()
    await task
    assert got(rig) == {(OLD_URL, OLD)}


@pytest.mark.parametrize("kind", KINDS)
async def test_two_edits_in_a_row_end_the_job_before_it_begins(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    before = await rig.runs()
    held = Held().reads(monkeypatch, "read_secret_file")
    with pytest.raises(SourceChanging):
        await held_job(rig, kind, held, lambda: edited(rig), lambda: edited(rig, THIRD_URL))
    assert calls(rig) == []
    assert await rig.runs() == before
    await run(rig, kind)  # tried again, it works
    assert got(rig) == {(THIRD_URL, NEW)}


@pytest.mark.parametrize("second", [False, True])
@pytest.mark.parametrize("ending", [off, removed], ids=["switched off", "removed"])
@pytest.mark.parametrize("kind", KINDS)
async def test_a_source_that_goes_while_the_files_are_read_ends_the_job_without_a_run(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str, ending: Any, second: bool
) -> None:
    before = await rig.runs()
    held = Held().reads(monkeypatch, "read_secret_file")
    steps = [lambda: edited(rig)] * second + [lambda: ending(rig)]
    await held_job(rig, kind, held, *steps)
    assert calls(rig) == []
    assert await rig.runs() == before


@pytest.mark.parametrize("kind", KINDS)
async def test_unbinding_while_the_files_are_read_reaches_the_job(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    held = Held().reads(monkeypatch, "read_secret_file")
    await held_job(rig, kind, held, lambda: unbind(rig))
    assert got(rig) == {(OLD_URL, REFUSED)}
    assert len(held.threads) == 1


# --- criterion 4: fixed at the start ------------------------------------------------------------


async def replaced(rig: Rig) -> None:
    write(placed(rig), NEW)


CHANGES: dict[str, tuple[Callable[[Rig], Awaitable[Any]], str | None]] = {
    "replaced": (replaced, NEW),
    "unbound": (unbind, REFUSED),
    "switched off": (off, None),
    "removed": (removed, None),
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", KINDS)
async def test_a_job_that_runs_keeps_what_it_read_and_the_next_does_not(
    rig: Rig, kind: str, change: str
) -> None:
    """The change comes before the connector first asks; a reconcile asks in ``permissions_of``
    too."""
    act, then = CHANGES[change]
    pause = Pause()
    asker(rig).hooks["ask"] = pause
    task = asyncio.create_task(run(rig, kind))
    await asyncio.wait_for(pause.reached.wait(), 10)
    await act(rig)
    pause.release()
    await task
    assert calls(rig) == [FIRST_CALL[kind], *(["permissions_of"] if kind == "reconcile" else [])]
    assert got(rig) == {(OLD_URL, OLD)}
    asker(rig).asked.clear()
    await run(rig, kind)
    assert got(rig) == (set() if then is None else {(OLD_URL, then)})


# --- decisions 1 to 4 ---------------------------------------------------------------------------


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secret_ahead, "read_seconds", 0.1)


async def test_a_late_answer_gives_the_running_job_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, short: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Two names of one directory: the first is read, the second hangs, and it is let go while the
    job runs. Neither can be used, and the log has one line, without a name."""
    write(rig.settings.secrets_dir / "placed_two", OLD)
    await approved(rig, "placed", "placed_two")
    connector = asker(rig)
    connector.keys = ("credential_ref", "other_ref")
    held = Held(free=1).reads(monkeypatch, "read_secret_file")
    pause = Pause()
    connector.hooks["ask"] = pause
    with caplog.at_level(logging.DEBUG):
        task = asyncio.create_task(run(rig, "sync"))
        await asyncio.wait_for(pause.reached.wait(), 10)
        held.release()
        assert await rig.env.secret_threads.placed.run(lambda: "after it") == "after it"
        assert len(held.threads) == 2
        pause.release()
        await task
    assert [value for _, _, value in connector.asked] == [REFUSED, REFUSED]
    lines = [r for r in caplog.records if r.getMessage() == "source secrets not read"]
    assert [getattr(line, "fields", None) for line in lines] == [
        {"source_id": str(rig.source_id), "unread": 2, "error": "TimeoutError"}
    ]
    for record in caplog.records:
        said = JsonFormatter().format(record) + repr(vars(record))
        assert "placed_two" not in said
        assert str(rig.settings.secrets_dir) not in said


async def test_a_missing_file_matters_only_when_it_is_asked_for(rig: Rig) -> None:
    await approved(rig, "placed", "absent")
    await run(rig, "sync")
    asker(rig).keys = ("credential_ref", "other_ref")
    await run(rig, "sync")
    assert [value for _, _, value in asker(rig).asked] == [OLD, OLD, REFUSED]


async def test_a_source_without_an_allowed_name_reads_its_row_once_and_starts_no_thread(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also while the volume hangs. With a name the row is read twice."""
    loads: list[int] = []
    threads: list[str] = []
    load, start = engine_source.load_source, SingleThread.run

    async def counted(*args: Any) -> Any:
        loads.append(1)
        return await load(*args)

    async def started(self: SingleThread, *args: Any) -> Any:
        threads.append(repr(self))
        return await start(self, *args)

    monkeypatch.setattr(engine_source, "load_source", counted)
    monkeypatch.setattr(SingleThread, "run", started)
    await run(rig, "sync")
    assert len(loads) == 2
    assert len(threads) == 1
    held = Held().reads(monkeypatch, "read_secret_file")
    try:
        for unused in (unbind, approved):  # referenced and not bound; no reference at all
            loads.clear()
            threads.clear()
            await unused(rig)
            for kind in KINDS:
                await asyncio.wait_for(run(rig, kind), 5)
            assert len(loads) == 2  # one for each job
            assert threads == []
        assert held.threads == []
    finally:
        held.release()


@pytest.mark.parametrize("kind", KINDS)
async def test_ten_jobs_during_a_hang_start_one_thread(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, short: None, kind: str
) -> None:
    held = Held().reads(monkeypatch, "read_secret_file")
    try:
        for _ in range(10):
            await run(rig, kind)
        assert {value for _, _, value in asker(rig).asked} == {REFUSED}
        assert len(held.threads) == 1
        assert held.threads[0].is_alive()
        assert held.threads[0] is not threading.main_thread()
    finally:
        held.release()
