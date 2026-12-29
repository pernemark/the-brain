"""Entry point: ``python -m brain.operations.operator_identity``, the operator's command that makes
a service identity an operator, or locks one out (``docs/work/M13-7.md`` decision 10;
``docs/developer-commands.md``, "Operator console").

Whoever can run it with the deployment's settings and the database password is the operator: it
has no login of its own and serves no port. Results go to stdout, log records to stderr. Exit codes:
0 success, 2 usage, 3 refused, 1 anything else: also a ``disable`` that could not end the requests,
or lock the identity, in time, which says that the identity is not known to be off. No error repeats
what was typed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections.abc import Mapping, Sequence
from typing import Final, NoReturn, TextIO

import psycopg

from brain.config import Settings
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import identity_commands as commands
from brain.operations.onboard_output_calc import text_lines
from brain.operations.retire_calc import as_json

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
FAILED_TEXT: Final = "operator_identity: the command failed"
NOT_ENDED_TEXT: Final = (
    "operator_identity: Not known to be off: a request that goes on can switch it on again. "
    "Run this again until it ends with 0. ({})"
)
STOPPED_ADD_TEXT: Final = "; a request to add this name was stopped"
REFUSALS: Final[Mapping[str, str]] = {
    commands.NOT_LISTED: "BRAIN_OPERATOR_IDENTITIES does not list this name",
    commands.UNKNOWN: "there is no service identity of this name",
    commands.DISABLED: "the identity is disabled: use enable",
    commands.NOT_EMPTY: "the identity holds principals or sources; an operator identity is empty",
}
HELPS: Final[Mapping[str, str]] = {
    "add": "store an enabled, empty service identity for a listed operator name",
    "show": "show the state of a service identity and whether its name is listed",
    "enable": "switch a listed, empty identity on again",
    "disable": (
        "lock an identity out at its next request, and end what is done in its name; takes any "
        "service identity, and one whose name is not listed or that is not empty cannot be "
        "switched on again with this command"
    ),
}


class _Parser(argparse.ArgumentParser):
    """argparse repeats what was typed: say only how it is used."""

    def error(self, message: str) -> NoReturn:
        del message
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: invalid arguments; see --help\n")


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="python -m brain.operations.operator_identity",
        description="Make a service identity an operator, or lock one out. The operator token of "
        "the console signs in as `operator`.",
        allow_abbrev=False,
    )
    sub = top.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, text in HELPS.items():
        command = sub.add_parser(name, help=text, description=text, allow_abbrev=False)
        command.add_argument("name", metavar="NAME", help="exact name of the service identity")
        command.add_argument("--json", action="store_true", help="print one JSON object")
    return top


def _say(fields: commands.Fields, args: argparse.Namespace, out: TextIO) -> None:
    for line in [as_json(fields)] if args.json else text_lines(fields):
        print(line, file=out)


def _refuse(code: str, args: argparse.Namespace, out: TextIO, *, stopped_add: bool) -> None:
    commands.logger.info("refused", extra={"fields": {"code": code}})
    text = REFUSALS[code] + (STOPPED_ADD_TEXT if stopped_add else "")
    print(as_json({"refused": text, "code": code}) if args.json else f"refused: {text}", file=out)


async def _execute(args: argparse.Namespace, settings: Settings) -> commands.Fields:
    listed = settings.operator_identities
    async with await psycopg.AsyncConnection.connect(
        **connection_kwargs(settings), autocommit=True
    ) as conn:
        if args.command == "add":
            return await commands.add(conn, args.name, listed)
        if args.command == "enable":
            return await commands.enable(conn, args.name, listed)
        if args.command == "disable":
            return await commands.disable(conn, args.name)
        return await commands.show(conn, args.name, listed)


def _run(args: argparse.Namespace, out: TextIO) -> int:
    try:
        settings = Settings()
        configure(settings)
        _say(asyncio.run(_execute(args, settings)), args, out)
        return OK
    except commands.Refused as refused:
        _refuse(refused.code, args, out, stopped_add=refused.stopped_add)
        return REFUSED
    except commands.NotEnded as left:  # no answer says "disabled"
        if left.unknown:
            _refuse(commands.UNKNOWN, args, out, stopped_add=False)
        print(NOT_ENDED_TEXT.format(left.error), file=sys.stderr)
        return FAILED
    except (Exception, KeyboardInterrupt) as error:
        # The type only: exception text may hold connection data or what was typed.
        commands.logger.error(
            "command failed", extra={"fields": {"exc_type": type(error).__name__}}
        )
        print(FAILED_TEXT, file=sys.stderr)
        return FAILED


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    out = sys.stdout
    if hasattr(out, "reconfigure"):
        out.reconfigure(errors="backslashreplace")
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        return _run(args, out)


if __name__ == "__main__":
    raise SystemExit(main())
