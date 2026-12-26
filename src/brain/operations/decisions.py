"""Entry point: ``python -m brain.operations.decisions``, for a database that went back, by a
restore or by a failover to a replica that lagged behind (``docs/work/M12-84.md``;
``docs/developer-commands.md``, "After a restore").

``save`` prints what people decided about the sources and the identities as one JSON object,
``compare FILE`` first whether such a file can show what was lost (``docs/work/M12-97.md``) and then
how the database differs from it, and ``sources-off`` switches every source off and empties the
queue of the requests. The first two change nothing.

Whoever can run it with the deployment's settings and the database password is the operator: it
has no login of its own and serves no port. Results go to stdout, log records to stderr. Exit codes:
0 success, 2 usage or a file that cannot be read or is not one of ``save``, 4 ``compare`` found a
difference, 1 anything else. No error holds a name or a value.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, NoReturn, TextIO

import psycopg

from brain.config import Settings
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import decisions_commands as commands
from brain.operations import decisions_file_calc as file_calc
from brain.operations.decisions_calc import Decisions
from brain.operations.onboard_output_calc import text_lines
from brain.operations.retire_calc import table

OK, FAILED, USAGE, DIFFERENT = 0, 1, 2, 4
SAVE, COMPARE, SOURCES_OFF = "save", "compare", "sources-off"
FAILED_TEXT: Final = "decisions: the command failed"
# The connection can end while the commit is under way.
UNCERTAIN_TEXT: Final = (
    "decisions: the command failed, and it may have switched the sources off or not: run it again"
)
IN_USE_TEXT: Final = (
    "decisions: nothing was changed: a process still holds a row of the sources or the requests. "
    "Stop everything that uses the database, and run it again"
)
TOO_LARGE_TEXT: Final = "decisions: this is more than `compare` can read: keep it with pg_dump"
NO_FILE_TEXT: Final = "decisions: the file is not there, may not be read, or is no regular file"
NOT_SAVED_TEXT: Final = "decisions: this is not a file of `decisions save`"
HELPS: Final = {
    SAVE: "print what people decided, as one JSON object; keep it as safely as a backup",
    COMPARE: "print whether a file of `save` can show what was lost, and how the database "
    "differs from it; ends with 4 when it does",
    SOURCES_OFF: "switch every source off, and take every queued request out of the queue",
}

logger = logging.getLogger("brain.operations.decisions")


class _Parser(argparse.ArgumentParser):
    """argparse repeats what was typed: say only how it is used."""

    def error(self, message: str) -> NoReturn:
        del message
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: invalid arguments; see --help\n")


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="python -m brain.operations.decisions",
        description="Save, compare and switch off what an older database brings back.",
        allow_abbrev=False,
    )
    sub = top.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, text in HELPS.items():
        command = sub.add_parser(name, help=text, description=text, allow_abbrev=False)
        if name == COMPARE:
            command.add_argument("file", metavar="FILE", type=Path, help="what `save` printed")
    return top


class _NoFile(Exception):
    """It is no file that can be read."""


def _bytes_of(path: Path) -> bytes | None:
    """The file, one byte more than allowed at most; None when it is no file that can be read. A
    FIFO is not waited for."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            return file.read(file_calc.MAX_BYTES + 1)
    except (OSError, ValueError):  # ValueError: a NUL in the path
        return None


def _saved(path: Path) -> Decisions:
    data = _bytes_of(path)
    if data is None:
        raise _NoFile
    return file_calc.parse(data)


async def _execute(command: str, was: Decisions | None, settings: Settings) -> tuple[int, str]:
    """The exit code and what to print; it exists only after the transaction has ended."""
    async with await psycopg.AsyncConnection.connect(
        **connection_kwargs(settings), autocommit=True
    ) as conn:
        if command == SAVE:
            found, _ = await commands.read(conn)
            return OK, file_calc.text_of(found)
        if command == COMPARE:
            assert was is not None
            first, differences = await commands.compare(conn, was)
            lines = table([first, *(each.row() for each in differences)], None)
            return DIFFERENT if differences else OK, "\n".join(lines)
        done = await commands.sources_off(conn)
        fields = {"switched_off": done.names, "requests_taken_out": done.requests}
        return OK, "\n".join(text_lines(fields))


def _run(args: argparse.Namespace, out: TextIO) -> int:
    try:
        was = _saved(args.file) if args.command == COMPARE else None
        settings = Settings()
        configure(settings)
        code, text = asyncio.run(_execute(args.command, was, settings))
        if text:
            print(text, file=out)
        out.flush()  # a full disk is a failure, not a warning after the end
        return code
    except _NoFile:
        print(NO_FILE_TEXT, file=sys.stderr)
        return USAGE
    except file_calc.NotSaved:
        print(NOT_SAVED_TEXT, file=sys.stderr)
        return USAGE
    except (Exception, KeyboardInterrupt) as error:
        # The type only: exception text may hold connection data or a stored value.
        logger.error("command failed", extra={"fields": {"exc_type": type(error).__name__}})
        text = UNCERTAIN_TEXT if args.command == SOURCES_OFF else FAILED_TEXT
        if isinstance(error, commands.StillInUse):
            text = IN_USE_TEXT
        elif isinstance(error, file_calc.TooLarge):
            text = TOO_LARGE_TEXT
        print(text, file=sys.stderr)
        return FAILED


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    out = sys.stdout
    if hasattr(out, "reconfigure"):  # a narrow terminal encoding must not fail after a commit
        out.reconfigure(errors="backslashreplace")
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        return _run(args, out)


if __name__ == "__main__":
    raise SystemExit(main())
