"""No connector-chosen text reaches the job queue, the run rows or the logs (M04-11 criterion 9).

A sync whose fake connector raises a ``ConnectorError`` subclass with the canary in its message,
``__cause__``, ``__context__`` and ``__notes__``, run by the real worker: ``jobs.last_error`` is the
class name when it passes the guards' rule, else ``Exception``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, jobs
from brain.core.connector_api import ConnectorError
from brain.core.job_registry import AFTER_RUN, JobHandler
from brain.core.job_types import Job
from tests.core.engine_support import Rig
from tests.core.test_worker import assert_nothing_leaked

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-TEXT"
WAIT = 30.0


def hostile(name: str) -> ConnectorError:
    cls = type(name, (ConnectorError,), {})
    try:
        try:
            raise ValueError(CANARY)
        except ValueError:
            raise cls(CANARY) from RuntimeError(CANARY)
    except ConnectorError as error:
        error.add_note(CANARY)
        return error  # its __context__ is the ValueError, its __cause__ the RuntimeError


async def test_a_class_name_outside_the_guards_rule_is_never_recorded(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    errors = [hostile("Named_Error"), hostile("Bad name!"), hostile("E" * 101)]
    expected = ["Named_Error", "Exception", "Exception"]
    served: list[ConnectorError] = list(errors)

    async def raise_next(*_: Any) -> None:
        raise served.pop(0)

    rig.connector.hooks["changes"] = raise_next
    rig.add("a")
    real_now = datetime.now(UTC)
    ids: list[UUID] = []
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        for index in range(3):
            ids.append(
                await jobs.enqueue(
                    conn,
                    "sync",
                    {"source_id": str(rig.source_id)},
                    f"sync:{index}",
                    real_now - timedelta(days=10 - index),
                    max_attempts=1,
                    clock=lambda: real_now - timedelta(days=11),
                )
            )
    stop = asyncio.Event()
    seen: list[Job] = []

    async def noop(job: Job) -> None:
        seen.append(job)

    task = asyncio.create_task(
        engine.run_worker(
            rig.env,
            stop,
            extra=[JobHandler("extract", noop, AFTER_RUN)],
            poll_seconds=0.01,
        )
    )
    try:
        async with asyncio.timeout(WAIT):
            while True:
                rows = await rig.rows("SELECT count(*) FROM jobs WHERE state = 'dead'")
                if rows[0][0] == 3:
                    break
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        await asyncio.wait_for(task, WAIT)
    found = [
        (await rig.rows("SELECT last_error FROM jobs WHERE id = %s", job_id))[0][0]
        for job_id in ids
    ]
    assert found == expected
    for table in ("jobs", "sync_runs", "sync_checkpoints", "assets"):
        text = "".join(r[0] for r in await rig.rows(f"SELECT row_to_json(t)::text FROM {table} t"))
        assert CANARY not in text, table
    assert [r[1] for r in await rig.runs()] == ["failed"] * 3
    assert [r[2]["error_class"] for r in await rig.runs()] == expected
    assert not seen  # a failed run triggers nothing
    assert_nothing_leaked(caplog, CANARY)
