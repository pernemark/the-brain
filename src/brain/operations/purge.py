"""Entry point: ``python -m brain.operations.purge``, one run of the purge of deleted and retired
content under the retention window (M12-6, ``docs/developer-commands.md``, "Purging deleted
content"). What it removes cannot be brought back from here.

Whoever can run it with the deployment's settings, secrets, mirrors and spool is the operator; the
deployment schedules it. Without ``BRAIN_PURGE_RETENTION_SECONDS`` nothing is purged. The window
is measured by the database's clock, which wrote the times it is compared with; when this
process's clock disagrees with it, one of them is wrong, and nothing is purged either.

A real run ends by replacing the record of the last run, which the operator metrics show (M12-24);
a dry run and a refused one write nothing.

The result goes to stdout, log records to stderr. Both hold counts, ids, codes and class names
only. Exit codes: 0 done; 1 a step failed or was busy (the next run goes on); 2 usage or settings;
3 refused, with nothing done.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import timedelta
from typing import Any, Final

import psycopg
from pydantic import ValidationError

from brain.config import Settings
from brain.core import log as core_log
from brain.core.catalog import purge as catalog
from brain.core.catalog.purge import Conn
from brain.core.content_ledger import ConnectionProvider
from brain.core.db import connection_kwargs
from brain.core.engine_env import Env
from brain.core.job_types import Clock, utc_now
from brain.core.s3_content_store import S3ContentStore
from brain.operations.purge_run import Moment, Purge, Report, logger
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient

DONE, STOPPED, USAGE, REFUSED = 0, 1, 2, 3
MAX_CLOCK_DIFFERENCE: Final = timedelta(seconds=300)
NO_POLICY: Final = "no retention policy"
RUNNING: Final = "another purge is running"
CLOCKS: Final = "the clocks disagree"
CODES: Final[Mapping[str, str]] = {
    NO_POLICY: "no_window",
    RUNNING: "busy",
    CLOCKS: "clocks_differ",
}
"""What a request of an operator ends with for each of these (``runner_steps``)."""
RUN_LOCK: Final = int.from_bytes(
    hashlib.sha256(b"brain-purge\x00").digest()[:8], "big", signed=True
)


class Refused(Exception):
    """Nothing was done; the argument is one of the fixed texts above."""


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog="python -m brain.operations.purge",
        description="Remove the stored copies of content whose retention window has passed.",
        allow_abbrev=False,
    )
    made.add_argument("--dry-run", action="store_true", help="count what is due, change nothing")
    made.add_argument("--json", action="store_true", help="print one JSON object")
    return made


def connections(settings: Settings) -> ConnectionProvider:
    """A connection per call, each closed after use: a run needs few, and holds its locks long."""

    @contextlib.asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        made = await psycopg.AsyncConnection.connect(**connection_kwargs(settings))
        async with made as conn:
            yield conn

    return connect


async def _moment(conn: Conn, window: int, clock: Clock) -> Moment:
    async with conn.transaction():
        row = await (await conn.execute("SELECT now()")).fetchone()
    assert row is not None  # one value
    if abs(clock() - row[0]) > MAX_CLOCK_DIFFERENCE:
        raise Refused(CLOCKS)
    return Moment(row[0], row[0] - timedelta(seconds=window))


@contextlib.asynccontextmanager
async def _alone(conn: Conn) -> AsyncIterator[None]:
    """The run's own lock, taken without waiting and given back by a statement when the run ends,
    however it ends: a closed session holds its locks until the server has ended it, a moment
    later."""
    async with conn.transaction():
        cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (RUN_LOCK,))
        row = await cursor.fetchone()
    if row != (True,):
        raise Refused(RUNNING)
    try:
        yield
    finally:
        try:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_unlock(%s)", (RUN_LOCK,))
        except psycopg.Error:
            await conn.close()  # the lock goes with the session, the outcome stays


async def execute(settings: Settings, *, dry_run: bool, clock: Clock = utc_now) -> Report:
    """One run, or with ``dry_run`` the due items of each class, reading the catalog alone."""
    window = settings.purge_retention_seconds
    if window is None:
        raise Refused(NO_POLICY)
    connect = connections(settings)
    async with contextlib.AsyncExitStack() as resources:
        conn = await resources.enter_async_context(connect())
        moment = await _moment(conn, window, clock)
        if dry_run:
            return Report(await catalog.count_due(conn, moment.cutoff))
        await resources.enter_async_context(_alone(conn))  # over every write of the run
        env = Env(settings, connect, S3ContentStore(settings, connect), clock)
        search = OpenSearchClient(settings)
        resources.push_async_callback(search.aclose)
        zoekt = ZoektClient(settings)
        resources.push_async_callback(zoekt.aclose)
        purge = Purge(env, search, zoekt, moment)
        due = await purge.count(conn)
        report = await purge.run()
        if due is not None:
            await purge.record(conn, due)  # on the locked connection: runs record in order
        return report


def _shown(report: Report, *, dry_run: bool, as_json: bool) -> str:
    problems = [problem.fields() for problem in report.problems]
    if as_json:
        found: dict[str, object] = {"dry_run": dry_run, **report.totals, "stopped": problems}
        return json.dumps(found)
    lines = [f"due {name}" if dry_run else name for name in report.totals]
    shown = [f"{line}: {n}" for line, n in zip(lines, report.totals.values(), strict=True)]
    for problem in problems:
        where = "" if problem["source_id"] is None else f" source {problem['source_id']}"
        shown.append(f"{problem['state']}: {problem['step']}{where} ({problem['error_type']})")
    return "\n".join(shown)


def _settings_error(error: ValidationError) -> str:
    """The keys and fixed messages of a settings error, never a value."""
    listed = error.errors(include_url=False, include_input=False, include_context=False)
    keys = [(".".join(map(str, entry["loc"])) or "(settings)", entry["msg"]) for entry in listed]
    return "\n".join(["purge: invalid settings", *(f"  {key}: {text}" for key, text in keys)])


def _run(arguments: argparse.Namespace, clock: Clock) -> tuple[int, str]:
    """The exit code and what goes to stdout."""
    try:
        settings = Settings()
    except ValidationError as error:
        print(_settings_error(error), file=sys.stderr)
        return USAGE, ""
    core_log.configure(settings)
    try:
        report = asyncio.run(execute(settings, dry_run=arguments.dry_run, clock=clock))
    except Refused as refused:
        text = str(refused)
        logger.info("purge_refused", extra={"fields": {"reason": text}})
        return REFUSED, json.dumps({"refused": text}) if arguments.json else f"refused: {text}"
    except Exception as error:
        print(f"purge: {type(error).__name__}", file=sys.stderr)  # its text may hold data
        return STOPPED, ""
    code = STOPPED if report.problems else DONE
    return code, _shown(report, dry_run=arguments.dry_run, as_json=arguments.json)


def main(argv: Sequence[str] | None = None, *, clock: Clock = utc_now) -> int:
    """The process entry; the exit code."""
    arguments = parser().parse_args(argv)  # exits 2 on a usage error
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        code, text = _run(arguments, clock)
    if text:
        print(text, file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
