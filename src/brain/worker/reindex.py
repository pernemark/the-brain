"""The operator's command that queues a reindex of one source (``docs/work/M12-4.md`` 7).

``python -m brain.worker.reindex --source NAME [--json]``. It reads ``Settings()``, opens the
database only, calls ``brain.search.reindex_job.request`` and does not wait for the job: the
worker runs it. Whoever can run it with the deployment's settings and database password is the
operator. The result goes to stdout; log records go to stderr.

Exit codes: ``0`` queued; ``1`` another error (the class name, never its text); ``2`` usage or
settings; ``3`` refused (unknown or disabled source, or the index is being rebuilt).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

import psycopg
from pydantic import ValidationError

from brain.config import Settings
from brain.core import log as core_log
from brain.core.catalog import sources
from brain.core.db import connection_kwargs
from brain.search import reindex_job
from brain.search.search_errors import IndexBusy
from brain.worker.command_output import say, settings_error

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
UNKNOWN_SOURCE: Final = "unknown source"
DISABLED_SOURCE: Final = "the source is disabled"
REBUILDING: Final = "the index is being rebuilt"


class Refused(Exception):
    """Nothing was done; the argument is one of the fixed texts above."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m brain.worker.reindex",
        description="Queue a reindex of one source. Settings come from BRAIN_* variables.",
        allow_abbrev=False,
    )
    parser.add_argument("--source", required=True, metavar="NAME", help="exact source name")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


async def queue(conn: psycopg.AsyncConnection[Any], source: sources.Source | None) -> UUID:
    """The id of the queued job, or :class:`Refused`."""
    if source is None:
        raise Refused(UNKNOWN_SOURCE)
    if not source.enabled:  # a removed source is disabled too
        raise Refused(DISABLED_SOURCE)
    try:
        return await reindex_job.request(conn, source.id)
    except IndexBusy:
        raise Refused(REBUILDING) from None


async def _queue(settings: Settings, name: str) -> tuple[UUID, UUID]:
    """The source's id and the id of the queued job."""
    async with await psycopg.AsyncConnection.connect(
        **connection_kwargs(settings), autocommit=True
    ) as conn:
        source = await sources.get_by_name(conn, name)
        job_id = await queue(conn, source)
        assert source is not None  # else it was refused
        return source.id, job_id


def _printable(text: str) -> str:
    """``text`` on one line, with control characters escaped."""
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in text)


def _run(arguments: argparse.Namespace) -> tuple[int, str]:
    """The exit code and the line or lines for stdout, empty for none."""
    try:
        settings = Settings()
    except ValidationError as error:
        say(settings_error("reindex", error))
        return USAGE, ""
    core_log.configure(settings)
    try:
        source_id, job_id = asyncio.run(_queue(settings, arguments.source))
    except Refused as refused:
        text = str(refused)
        return REFUSED, json.dumps({"refused": text}) if arguments.json else f"refused: {text}"
    except Exception as error:
        say(f"reindex: {type(error).__name__}")  # its text may hold connection or catalog data
        return FAILED, ""
    found = {"source": arguments.source, "source_id": str(source_id), "job_id": str(job_id)}
    if arguments.json:
        return OK, json.dumps(found)
    return OK, "\n".join(f"{key}: {_printable(value)}" for key, value in found.items())


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry; the exit code."""
    arguments = _parser().parse_args(argv)  # exits 2 on a usage error
    out = sys.stdout
    if hasattr(out, "reconfigure"):  # a narrow terminal encoding must not fail after a commit
        out.reconfigure(errors="backslashreplace")
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        code, text = _run(arguments)
    if text:
        print(text, file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
