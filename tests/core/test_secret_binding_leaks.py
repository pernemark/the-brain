"""Canary leak test for the bound secret reader (M12-7 criterion 6) on real PostgreSQL.

Secret files hold ``LEAK-CANARY-SECRET-<hex>`` under names ``canary_<hex>``. Jobs run through the
real worker (``engine.run_worker``) with a DEBUG handler and the JSON formatter on the root logger,
covering criterion 5 (a), (b), (c), (f) and a successful read, with a connector that lets the
refusal fail its run as a real connector would. Afterwards neither a canary value nor a canary
name is in any log record (message, arguments, ``extra``, exception text and traceback), in any
table but ``sources`` (the configuration names it) and ``source_secret_bindings`` (the binding
names it), or in any exception's ``str``/``repr``/traceback or its chained context and cause.
Synthetic names and values only."""

from __future__ import annotations

import asyncio
import logging
import secrets
import traceback
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, jobs
from brain.core.catalog import secret_bindings
from brain.core.log import JsonFormatter
from brain.core.secret_refs import Secret
from tests.core.engine_support import Rig
from tests.core.secret_binding_support import (
    REFUSED,
    bind_names,
    configure,
    force_binding,
    probe,
    probe_rig,
    unbind,
)

pytestmark = pytest.mark.anyio

NAME_A = f"canary_{secrets.token_hex(6)}"
NAME_B = f"canary_{secrets.token_hex(6)}"
VALUE_A = f"LEAK-CANARY-SECRET-{secrets.token_hex(8)}"
VALUE_B = f"LEAK-CANARY-SECRET-{secrets.token_hex(8)}"
PLATFORM_VALUE = f"LEAK-CANARY-SECRET-{secrets.token_hex(8)}"
CANARIES = (NAME_A, NAME_B, VALUE_A, VALUE_B, PLATFORM_VALUE, "LEAK-CANARY-SECRET")
CONFIG: dict[str, Any] = {
    "base_url": "https://source.invalid/api",
    "credential_ref": NAME_A,
    "other_ref": NAME_B,
}
EXEMPT_TABLES = ("sources", "source_secret_bindings")


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(JsonFormatter())
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700)
    (directory / NAME_A).write_text(VALUE_A + "\n")
    (directory / NAME_B).write_text(VALUE_B + "\n")
    (directory / "database_password").write_text(PLATFORM_VALUE + "\n")
    return directory


def now() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def working(rig: Rig) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run_worker(rig.env, stop, clock=now, poll_seconds=0.01))
    try:
        yield
    finally:
        stop.set()
        await task


async def run_job(rig: Rig, key: str) -> str:
    """One sync job through the real worker, one attempt; its final state."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        job_id: UUID = await jobs.enqueue(
            conn, "sync", {"source_id": str(rig.source_id)}, key, max_attempts=1, clock=now
        )
    async with working(rig), asyncio.timeout(30):
        while True:
            async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
                job = await jobs.get(conn, job_id)
            assert job is not None
            if job.state in ("succeeded", "dead"):
                return job.state
            await asyncio.sleep(0.02)


def chain(error: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        if error.__cause__ is not None:
            yield from chain(error.__cause__)
        error = error.__context__


def said_by(record: logging.LogRecord) -> str:
    parts = [record.getMessage(), repr(record.args), repr(vars(record))]
    if record.exc_info:
        parts.append("".join(traceback.format_exception(*record.exc_info)))
    if record.exc_text:
        parts.append(record.exc_text)
    return " ".join(parts)


async def every_table_but_the_exempt(rig: Rig) -> str:
    tables = await rig.rows(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
    )
    dumped: list[str] = []
    for (table,) in tables:
        if table in EXEMPT_TABLES:
            continue
        dumped.extend(str(row) for row in await rig.rows(f'SELECT t::text FROM "{table}" t'))
    return "\n".join(dumped)


async def test_no_canary_value_or_name_leaks_from_any_run(
    engine_url: str, secrets_dir: Path, capture: Capture
) -> None:
    async with probe_rig(engine_url, secrets_dir) as rig:
        probe(rig).raise_refusal = True
        rig.add("doc", b"synthetic content")
        await configure(rig, CONFIG)
        states = [await run_job(rig, "a-no-binding")]  # (a)
        await bind_names(rig, NAME_A)
        states.append(await run_job(rig, "read"))  # a successful read
        await configure(rig, {**CONFIG, "base_url": "https://elsewhere.invalid/api"})
        states.append(await run_job(rig, "b-outdated"))  # (b)
        digest = await configure(rig, {**CONFIG, "credential_ref": "database_password"})
        await force_binding(rig, digest, "database_password", NAME_B)
        states.append(await run_job(rig, "c-platform"))  # (c)
        await configure(rig, CONFIG)
        await bind_names(rig, NAME_A)
        states.append(await run_job(rig, "f-before"))
        await unbind(rig)
        states.append(await run_job(rig, "f-after-unbind"))  # (f)
        assert states == ["dead", "succeeded", "dead", "dead", "succeeded", "dead"]
        assert probe(rig).outcomes == [
            REFUSED,
            "read:" + VALUE_A,
            REFUSED,
            REFUSED,
            "read:" + VALUE_A,
            REFUSED,
        ]
        assert any(line for line in capture.lines if "source secrets not bound" in line)
        assert await rig.one("SELECT count(*) FROM jobs WHERE last_error IS NOT NULL") == 4

        logged = "\n".join(capture.lines + [said_by(r) for r in capture.records])
        stored = await every_table_but_the_exempt(rig)
        raised = "\n".join(
            f"{e!s} {e!r} {''.join(traceback.format_exception(e))}"
            for error in probe(rig).errors
            for e in chain(error)
        )
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            binding = await secret_bindings.get(conn, rig.source_id)
            await bind_names(rig, NAME_A, NAME_B)
            binding = await secret_bindings.get(conn, rig.source_id)
        source = probe(rig).sources[1]
        objects = [binding, source.secrets, source.secret("credential_ref"), Secret(VALUE_B)]
        shown = " ".join(f"{o!r} {o!s}" for o in objects)
        for canary in CANARIES:
            assert canary not in logged, "a canary is in a log record"
            assert canary not in stored, "a canary is in a table"
            assert canary not in raised, "a canary is in an exception"
            assert canary not in shown, "a canary is in a repr or str"
