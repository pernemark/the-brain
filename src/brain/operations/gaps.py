"""Entry point: ``python -m brain.operations.gaps``, the operator's report of what is missing
(M12-3, ``docs/developer-commands.md``, "Finding gaps").

It counts every item, also those that nobody may see, so it is for operators only: whoever can run
it with the deployment's settings and the database password. It has no login of its own, serves no
port and writes nothing. No item is named; a reason is shown only as a code. No settings of a source
are read.

The console's ``GET /api/gaps`` and the tool ``list_gaps`` give the same report in pages, by
:func:`page` (``docs/work/M13-20.md``); the operator check is theirs.

All reads of a run are in one read-only snapshot. Results go to stdout; log records go to stderr.
Exit codes: 0 success (gaps or not), 2 usage, 3 refused, 1 anything else.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any, NoReturn, TextIO
from uuid import UUID

import psycopg

from brain.config import Settings
from brain.core.catalog import gap_counts, source_overview
from brain.core.catalog.source_overview import REMOVED, SourceState
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import gap_reads
from brain.operations.gap_calc import (
    Fields,
    collection_fields,
    has_gap,
    source_fields,
    text_lines,
)
from brain.operations.gap_page_calc import GapPage, Place, SourceRows, left
from brain.operations.read_snapshot import MAX_TIMEOUT_SECONDS, Connection, read_snapshot
from brain.operations.retire_calc import as_json, escape

Connect = Callable[[Settings], Awaitable[AbstractAsyncContextManager[Any]]]

EXIT_FAILED = 1
EXIT_REFUSED = 3
FAILED_TEXT = "gaps: the command failed"
UNKNOWN_SOURCE = "unknown source"
DEFAULT_TIMEOUT_SECONDS = 60

logger = logging.getLogger("brain.operations.gaps")


class UnknownSource(Exception):
    """No source has exactly the name given. Fixed text."""


class UnknownPlace(Exception):
    """A page is asked for after a source that does not exist. Fixed text."""


class _Parser(argparse.ArgumentParser):
    """Usage errors echo what was typed: escape it as catalog text is escaped."""

    def error(self, message: str) -> NoReturn:
        super().error(escape(message))


def _timeout(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(f"must be from 1 to {MAX_TIMEOUT_SECONDS}")
    return value


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="python -m brain.operations.gaps",
        description="Show what each source and collection holds, what is missing, and why.",
        allow_abbrev=False,
    )
    top.add_argument(
        "source", metavar="SOURCE", nargs="?", help="exact source name (default: every source)"
    )
    top.add_argument(
        "--only-gaps", action="store_true", help="leave out the collections that miss nothing"
    )
    top.add_argument(
        "--timeout-seconds",
        type=_timeout,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"bound of each database statement, 1 to {MAX_TIMEOUT_SECONDS} (default 60)",
    )
    top.add_argument("--json", action="store_true", help="print one JSON object")
    return top


async def _source(conn: Connection, source: SourceState, only_gaps: bool) -> SourceRows:
    """What the report has of one source. The caller supplies the snapshot."""
    held = await gap_counts.read(conn, source.id)
    groups = await gap_reads.fetched_groups(conn, source.id)
    code = await gap_reads.code_groups(conn, source.id)
    rows = []
    for each in held.collections:
        key = each.counts.collection_id
        fields = collection_fields(each, groups.get(key, ()), code.get(key, ()))
        if has_gap(fields) or not only_gaps:
            rows.append((key, fields))
    sync, check = await source_overview.last_runs(conn, source.id)
    head = source_fields(
        source.name,
        source.state,
        held,
        (),
        only_gaps=only_gaps,
        last_sync_error=None if sync is None else sync.error_class,
        last_reconcile_error=None if check is None else check.error_class,
    )
    del head["collections"]
    return SourceRows(source.id, head, rows)


async def report(
    conn: Connection, source_name: str | None, *, only_gaps: bool, timeout_seconds: int
) -> list[Fields]:
    """The fields of each source, by name: every source that is not removed, or the one named (a
    removed one too, whose state says so). ``conn`` is idle, and is idle again afterwards."""
    found: list[Fields] = []
    async with read_snapshot(conn, timeout_seconds=timeout_seconds):
        listed = await source_overview.states(conn, include_removed=source_name is not None)
        if source_name is not None:
            listed = [each for each in listed if each.name == source_name]
            if not listed:
                raise UnknownSource
        for source in listed:
            read = await _source(conn, source, only_gaps)
            found.append({**read.head, "collections": [fields for _, fields in read.rows]})
    return found


async def page(
    conn: Connection, source_id: UUID | None, *, only_gaps: bool, after: Place | None, limit: int
) -> Fields:
    """The part of :func:`report` that follows ``after``, in the caller's snapshot: at most
    ``limit`` collections, each source with its ``id``, and ``next``. It reads one source after the
    other, and none after the one that shows that more is left.

    The place of ``after`` is looked up among the removed sources too. Without ``source_id`` a
    source that was removed since the last page is passed over, as in the report without a name."""
    listed = await source_overview.states(conn, source_id=source_id, include_removed=True)
    if source_id is not None and not listed:
        raise UnknownSource
    if after is not None:
        ids = [each.id for each in listed]
        if after.source_id not in ids:
            raise UnknownPlace
        listed = listed[ids.index(after.source_id) + (1 if after.whole else 0) :]
    made = GapPage(limit)
    for source in listed:
        if source.state == REMOVED and source_id is None:
            continue
        found = await _source(conn, source, only_gaps)
        if after is not None and source.id == after.source_id:
            found = left(found, after)
            if not found.rows:
                continue
        made.add(found)
        if made.full:
            break
    return made.fields()


async def _connect(settings: Settings) -> AbstractAsyncContextManager[Any]:
    return await psycopg.AsyncConnection.connect(**connection_kwargs(settings), autocommit=True)


async def _execute(args: argparse.Namespace, settings: Settings, connect: Connect) -> list[str]:
    async with await connect(settings) as conn:
        found = await report(
            conn,
            args.source,
            only_gaps=args.only_gaps,
            timeout_seconds=args.timeout_seconds,
        )
    return [as_json({"sources": found})] if args.json else text_lines(found)


def _run(args: argparse.Namespace, connect: Connect, out: TextIO) -> int:
    try:
        settings = Settings()
        configure(settings)
        for line in asyncio.run(_execute(args, settings, connect)):
            print(line, file=out)
        return 0
    except UnknownSource:
        logger.info("refused", extra={"fields": {"code": "unknown_source"}})
        refused = as_json({"refused": UNKNOWN_SOURCE})
        print(refused if args.json else f"refused: {UNKNOWN_SOURCE}", file=out)
        return EXIT_REFUSED
    except Exception as error:
        # The type only: exception text may hold connection data or catalog text.
        logger.error("command failed", extra={"fields": {"exc_type": type(error).__name__}})
        print(FAILED_TEXT, file=sys.stderr)
        return EXIT_FAILED


def main(argv: Sequence[str] | None = None, *, connect: Connect = _connect) -> int:
    args = parser().parse_args(argv)
    out = sys.stdout
    if hasattr(out, "reconfigure"):  # a narrow terminal encoding must not fail the report
        out.reconfigure(errors="backslashreplace")
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        return _run(args, connect, out)


if __name__ == "__main__":
    raise SystemExit(main())
