"""Entry point: ``python -m brain.operations.retire``, the operator's command that retires a
collection (M12-5, ``docs/developer-commands.md``, "Retiring a collection").

Whoever can run it with the deployment's settings and the database password is the operator: it
has no login of its own and serves no port. Results go to stdout; log records go to stderr, so
that stdout holds the result alone. Exit codes: 0 success, 2 usage, 3 refused, 1 anything else: also
a ``retire`` that could not end the requests that would reinstate the collection, which says that it
is not known to be retired.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any, NoReturn, TextIO

import psycopg

from brain.config import Settings
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import retire_commands as commands
from brain.operations.retire_calc import as_json, escape, lines, table
from brain.permissions.collection_states import MAX_LIMIT

Connect = Callable[[Settings], Awaitable[AbstractAsyncContextManager[Any]]]

EXIT_FAILED = 1
EXIT_REFUSED = 3
FAILED_TEXT = "retire: the command failed"
NOT_ENDED_TEXT = (
    "retire: Not known to be retired: a request that goes on can reinstate it. "
    "Run this again until it ends with 0. ({})"
)
REFUSALS = {
    commands.UNKNOWN_SOURCE: "unknown source",
    commands.UNKNOWN_COLLECTION: "unknown collection",
}


class _Parser(argparse.ArgumentParser):
    """Usage errors echo what was typed: escape it as catalog text is escaped."""

    def error(self, message: str) -> NoReturn:
        super().error(escape(message))


def _limit(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= MAX_LIMIT:
        raise argparse.ArgumentTypeError(f"must be from 1 to {MAX_LIMIT}")
    return value


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="python -m brain.operations.retire",
        description="Retire a collection (hide its items from every caller) or reinstate it.",
        allow_abbrev=False,
    )
    sub = top.add_subparsers(dest="command", required=True, parser_class=_Parser)
    helps = {
        "list": "list the collections of a source",
        "show": "show one collection",
        "retire": "hide every item of a collection",
        "reinstate": "make a retired collection live again",
    }
    for name, text in helps.items():
        command = sub.add_parser(name, help=text, description=text, allow_abbrev=False)
        command.add_argument("source", metavar="SOURCE", help="exact source name")
        if name == "list":
            command.add_argument("--after", metavar="ID", help="start after this external id")
            command.add_argument("--limit", type=_limit, default=100, help="1 to 1000")
        else:
            command.add_argument("collection", metavar="COLLECTION", help="exact external id")
        command.add_argument("--json", action="store_true", help="print one JSON object")
    return top


async def _connect(settings: Settings) -> AbstractAsyncContextManager[Any]:
    return await psycopg.AsyncConnection.connect(**connection_kwargs(settings), autocommit=True)


async def _execute(args: argparse.Namespace, settings: Settings, connect: Connect) -> list[str]:
    """The lines to print; they exist only after every transaction has committed."""
    async with await connect(settings) as conn:
        if args.command == "list":
            page = await commands.list_collections(conn, args.source, args.after, args.limit)
            if args.json:
                return [as_json({"collections": page.rows, "next": page.next_id})]
            return table(page.rows, page.next_id)
        run = {"show": commands.show, "retire": commands.retire, "reinstate": commands.reinstate}
        row = await run[args.command](conn, args.source, args.collection)
    return [as_json(row)] if args.json else lines(row)


def _run(args: argparse.Namespace, connect: Connect, out: TextIO) -> int:
    log = commands.logger
    try:
        settings = Settings()
        configure(settings)
        found = asyncio.run(_execute(args, settings, connect))
        for line in found:
            print(line, file=out)
        return 0
    except commands.Refused as refused:
        log.info("refused", extra={"fields": {"code": refused.code}})
        text = REFUSALS[refused.code]
        print(as_json({"refused": text}) if args.json else f"refused: {text}", file=out)
        return EXIT_REFUSED
    except commands.NotEnded as left:  # no answer says "retired"
        print(NOT_ENDED_TEXT.format(left.error), file=sys.stderr)
        return EXIT_FAILED
    except Exception as error:
        # The type only: exception text may hold connection data or catalog text.
        fields = {"exc_type": type(error).__name__}
        log.error("command failed", extra={"fields": fields})
        print(FAILED_TEXT, file=sys.stderr)
        return EXIT_FAILED


def main(argv: Sequence[str] | None = None, *, connect: Connect = _connect) -> int:
    args = parser().parse_args(argv)
    out = sys.stdout
    if hasattr(out, "reconfigure"):  # a narrow terminal encoding must not fail after a commit
        out.reconfigure(errors="backslashreplace")
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        return _run(args, connect, out)


if __name__ == "__main__":
    raise SystemExit(main())
