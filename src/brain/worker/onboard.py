"""The operator's command to add a source (``docs/work/M12-8.md``; ``docs/developer-commands.md``,
"Source onboarding"): ``python -m brain.worker.onboard``.

It is here because only the composition root registers connector types (M09-1 decision 2). It parses
the arguments, reads ``Settings()``, sets up logging, registers the connectors, gives connections,
calls one function of ``brain.operations.onboard_commands`` per subcommand and prints its result.
It checks nothing itself. Whoever can run it with the deployment's settings and the database
password is the operator: it has no login and serves no port.

Results and refusals go to stdout, log records to stderr. Exit codes: 0 success; 2 usage;
3 refused; 4 a dry run with a failure or a time-out; 1 anything else, with fixed text on stderr.
A usage error never repeats what was typed.

``disable`` is the emergency stop (``docs/work/M13-35.md``): it needs the database alone, and 0
means that "off" is committed and that no request is left that would switch the source on again.
When those could not be ended (``docs/work/M13-38.md`` decision 2) the result is printed, since the
source is off, then a fixed text on stderr, and the exit code is 1. So for ``unbind``. ``disable``
waits without a limit for whoever holds the source's row, and says once on stderr that it still
waits.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NoReturn, TextIO

import psycopg
from pydantic import ValidationError

from brain.config import Settings
from brain.core.connector_api import registered_types
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import dry_run, onboard_commands
from brain.operations.onboard_commands import Context, Result
from brain.operations.onboard_output_calc import text_lines
from brain.operations.onboard_source import Refused
from brain.operations.retire_calc import as_json, escape
from brain.worker.command_output import settings_error
from brain.worker.composition import Entries, register_connectors
from brain.worker.connectors import CONNECTORS

OK, FAILED, USAGE, REFUSED, NOT_PASSED = 0, 1, 2, 3, 4
FAILED_TEXT = "onboard: the command failed"
NOT_ENDED_TEXT = "onboard: its requests were not ended, run this again."
WAITING_SECONDS = 10.0
WAITING_TEXT = (
    "onboard: still waiting, the source is not switched off yet. "
    "If it stays so, restart the console."
)

logger = logging.getLogger("brain.operations.onboard")

COMMANDS: dict[str, Callable[[Context, argparse.Namespace], Awaitable[Result]]] = {
    "check": lambda context, args: onboard_commands.check(context, args.file),
    "add": lambda context, args: onboard_commands.add(context, args.file),
    "update": lambda context, args: onboard_commands.update(context, args.name, args.file),
    "show": lambda context, args: onboard_commands.show(context, args.name),
    "bind": lambda context, args: onboard_commands.bind(
        context, args.name, args.digest, args.secret, args.source_state
    ),
    "unbind": lambda context, args: onboard_commands.unbind(context, args.name),
    "dry-run": lambda context, args: onboard_commands.dry_run(
        context, args.name, args.sample, args.timeout, args.digest
    ),
    "enable": lambda context, args: onboard_commands.enable(context, args.name, args.digest),
    "disable": lambda context, args: onboard_commands.disable(context, args.name),
}
HELPS = {
    "check": "validate a definition file, writing nothing",
    "add": "create a source from a definition file, disabled",
    "update": "replace the configuration and schedules of a source (this voids its binding)",
    "show": "show a source's digest, referenced secret names and binding",
    "bind": "let the source's connector read exactly these secrets",
    "unbind": "take every secret away from the source's connector",
    "dry-run": "run the connector once, storing nothing, and print counts",
    "enable": "switch a source on",
    "disable": "switch a source off, the emergency stop",
}


class _Parser(argparse.ArgumentParser):
    """argparse repeats what was typed, a secret's name included: say only how it is used."""

    def error(self, message: str) -> NoReturn:
        del message
        self.print_usage(sys.stderr)
        more = "; see --help" if self.add_help else ""
        self.exit(USAGE, f"{self.prog}: invalid arguments{more}\n")


def _bounded(high: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        value = int(text)
        if not 1 <= value <= high:
            raise ValueError
        return value

    return parse


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="python -m brain.worker.onboard",
        description="Add a source: check, add, show, bind, dry-run, enable. Stop one: disable. "
        "Settings come from BRAIN_* variables and must be the worker's.",
        allow_abbrev=False,
    )
    sub = top.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, text in HELPS.items():
        # `disable --help` would end with 0 for a source of that name, which stays on.
        helps = name != "disable"
        command = sub.add_parser(
            name, help=text, description=text, allow_abbrev=False, add_help=helps
        )
        if name not in ("check", "add"):
            command.add_argument("name", metavar="NAME", help="exact source name")
        if name in ("check", "add", "update"):
            command.add_argument("file", metavar="FILE", type=Path, help="definition (TOML)")
        if name == "bind":
            command.add_argument("--digest", metavar="D", required=True, help="from show")
            command.add_argument(
                "--source-state",
                metavar="S",
                help="from show; required for a credential that was entered in the console",
            )
            command.add_argument(
                "--secret", metavar="N", action="append", default=[], help="a name; repeat"
            )
        if name in ("dry-run", "enable"):
            command.add_argument(
                "--digest", metavar="D", help="from show; required while nobody has confirmed it"
            )
        if name == "dry-run":
            command.add_argument(
                "--sample",
                metavar="N",
                type=_bounded(dry_run.MAX_SAMPLE),
                default=dry_run.DEFAULT_SAMPLE,
                help=f"items to read, 1 to {dry_run.MAX_SAMPLE} (default %(default)s)",
            )
            command.add_argument(
                "--timeout",
                metavar="S",
                type=_bounded(dry_run.MAX_TIMEOUT_SECONDS),
                default=dry_run.DEFAULT_TIMEOUT_SECONDS,
                help=f"seconds, 1 to {dry_run.MAX_TIMEOUT_SECONDS} (default %(default)s)",
            )
        command.add_argument("--json", action="store_true", help="print one JSON object")
    return top


def _context(settings: Settings) -> Context:
    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(
            **connection_kwargs(settings), autocommit=True
        ) as conn:
            yield conn

    return Context(settings, connect, registered_types())


async def _execute(args: argparse.Namespace, settings: Settings) -> Result:
    if args.command != "disable":
        return await COMMANDS[args.command](_context(settings), args)
    waiting = asyncio.get_running_loop().call_later(
        WAITING_SECONDS, lambda: print(WAITING_TEXT, file=sys.stderr, flush=True)
    )
    try:
        return await COMMANDS[args.command](_context(settings), args)
    finally:
        waiting.cancel()


def _run(args: argparse.Namespace, connectors: Entries, out: TextIO) -> int:
    try:
        settings = Settings()
    except ValidationError as error:
        print(settings_error("onboard", error), file=sys.stderr)
        return FAILED
    try:
        configure(settings)
        register_connectors(connectors)
        result = asyncio.run(_execute(args, settings))
        shown = [as_json(result.fields)] if args.json else text_lines(result.fields)
        for line in shown:
            print(line, file=out)
        if not result.requests_ended:
            print(NOT_ENDED_TEXT, file=sys.stderr)
            return FAILED
        return OK if result.passed else NOT_PASSED
    except Refused as refused:
        # Its text may hold a secret's name: for the operator's eyes, never for the log.
        known = None if refused.source_id is None else str(refused.source_id)
        logger.info("refused", extra={"fields": {"code": refused.code, "source_id": known}})
        text = str(refused)
        fields = {"refused": text, "code": refused.code}
        print(as_json(fields) if args.json else f"refused: {escape(text)}", file=out)
        return REFUSED
    except (Exception, KeyboardInterrupt) as error:
        # The type only: exception text may hold connection data or a stored value.
        logger.error("command failed", extra={"fields": {"exc_type": type(error).__name__}})
        print(FAILED_TEXT, file=sys.stderr)
        return FAILED


def main(argv: Sequence[str] | None = None, *, connectors: Entries = CONNECTORS) -> int:
    """The process entry; the exit code. ``connectors`` are the types to register."""
    args = parser().parse_args(argv)
    out = sys.stdout
    if hasattr(out, "reconfigure"):  # a narrow terminal encoding must not fail after a commit
        out.reconfigure(errors="backslashreplace")
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        return _run(args, connectors, out)


if __name__ == "__main__":
    raise SystemExit(main())
