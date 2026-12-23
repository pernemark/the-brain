"""Entry point: ``python -m brain.operations.gaps``, the operator's report of what is missing
(M12-3, ``docs/developer-commands.md``, "Finding gaps").

It counts every item, also those that nobody may see, so it is for operators only: whoever can run
it with the deployment's settings and the database password. It has no login of its own, serves no
port and writes nothing. No item is named; a reason is shown only as a code.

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

import psycopg

from brain.config import Settings
from brain.core.catalog import gap_counts, source_overview
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import gap_reads
from brain.operations.gap_calc import Fields, collection_fields, source_fields, text_lines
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


async def report(
    conn: Connection,
    source_name: str | None,
    *,
    only_gaps: bool,
    timeout_seconds: int,
    settings_named: str | None,
) -> list[Fields]:
    """The fields of each source, by name: every source that is not removed, or the one named (a
    removed one too, whose state says so). ``conn`` is idle, and is idle again afterwards."""
    found: list[Fields] = []
    async with read_snapshot(conn, timeout_seconds=timeout_seconds):
        listed = await source_overview.overview(
            conn, settings_named=settings_named, include_removed=source_name is not None
        )
        if source_name is not None:
            listed = [each for each in listed if each.name == source_name]
            if not listed:
                raise UnknownSource
        for source in listed:
            held = await gap_counts.read(conn, source.id)
            groups = await gap_reads.fetched_groups(conn, source.id)
            collections = [
                collection_fields(each, groups.get(each.counts.collection_id, ()))
                for each in held.collections
            ]
            found.append(
                source_fields(source.name, source.state, held, collections, only_gaps=only_gaps)
            )
    return found


async def _connect(settings: Settings) -> AbstractAsyncContextManager[Any]:
    return await psycopg.AsyncConnection.connect(**connection_kwargs(settings), autocommit=True)


async def _execute(args: argparse.Namespace, settings: Settings, connect: Connect) -> list[str]:
    async with await connect(settings) as conn:
        found = await report(
            conn,
            args.source,
            only_gaps=args.only_gaps,
            timeout_seconds=args.timeout_seconds,
            settings_named=settings.embeddings_credential_ref,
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
