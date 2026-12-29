"""``python -m brain.operations.service_identity``: the service identities that read content
(``docs/work/M12-85.md``; what each command does is ``service_identity_commands``).

It runs with the deployment's settings and the database password: it has no login, and whoever
may run it may change who reads what. Operator identities are not changed here.

**Exit codes.** 0 success; 2 usage; 3 refused, with the code on standard output; 1 anything else,
a change whose requests could not be ended among it. ``--json`` prints one object. A refusal
repeats no value that was given.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections.abc import Sequence
from typing import Any, Final, NoReturn, TextIO

import psycopg

from brain.config import Settings
from brain.core.db import connection_kwargs
from brain.core.log import configure
from brain.operations import identity_commands
from brain.operations import service_identity_commands as commands
from brain.operations.onboard_output_calc import text_lines
from brain.operations.retire_calc import as_json

OK: Final = 0
FAILED: Final = 1
USAGE: Final = 2
REFUSED: Final = 3

REFUSALS: Final = {
    commands.UNKNOWN: "no service identity has this name",
    commands.OPERATOR: (
        "this is the name of an operator identity; use brain.operations.operator_identity"
    ),
    commands.EXISTS: "an identity of this name is there, and is on or holds something",
    commands.CHANGED: "it holds something else than what you looked at; run `show` again",
    commands.REMOVED: "a source that was named is removed",
    commands.NO_SOURCE: "a source that was named is not there",
    commands.INVALID: "a name or a principal is not one that a reading identity may have",
}
NOT_ENDED_TEXT: Final = (
    "{}, but requests that would undo that could not be ended ({}): run the command again until it "
    "ends with 0"
)
NOT_OFF_TEXT: Final = (
    "Not known to be off: a request that goes on can switch it on again. Run the command again "
    "until it ends with 0 ({})"
)
FAILED_TEXT: Final = "error: the command failed; look at what is stored with `show`"
SIGN_IN_TEXT: Final = (
    "It can sign in only when the file of the callers' tokens has a line for it: "
    "see docs/developer-commands.md."
)

HELPS: Final = {
    "list": "every service identity: state and numbers",
    "show": "what one holds, and the digest that `enable` needs: a new one after every change",
    "add": "add it, switched off and empty",
    "disable": "switch it off",
    "enable": "switch it on, holding what `show` said",
    "set-sources": "replace the sources that it reads; none given means none",
    "set-principals": "replace its principals; none given means none",
}
_SETS: Final = {"set-sources": commands.SOURCES, "set-principals": commands.PRINCIPALS}


class _Parser(argparse.ArgumentParser):
    """Errors say only that the arguments are wrong: a typed value is never shown."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: invalid arguments; see --help\n")


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="python -m brain.operations.service_identity",
        description="Look at and change the service identities that read content.",
        allow_abbrev=False,
    )
    sub = top.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, text in HELPS.items():
        command = sub.add_parser(name, help=text, description=text, allow_abbrev=False)
        command.add_argument("--json", action="store_true", help="print one JSON object")
        if name != "list":
            command.add_argument("name", metavar="NAME", help="exact name of the service identity")
        if name == "enable":
            command.add_argument(
                "--expected", required=True, metavar="DIGEST", help="the digest that `show` prints"
            )
        if name == "set-sources":
            command.add_argument(
                "--source",
                dest="values",
                action="append",
                default=[],
                metavar="NAME",
                help="exact name of a source; repeat for more",
            )
        if name == "set-principals":
            command.add_argument(
                "--principal",
                dest="values",
                action="append",
                default=[],
                metavar="PRINCIPAL",
                help="a principal as the source names it; repeat for more",
            )
    return top


async def _execute(args: argparse.Namespace, settings: Settings) -> commands.Fields:
    listed = settings.operator_identities
    async with await psycopg.AsyncConnection.connect(
        **connection_kwargs(settings), autocommit=True
    ) as conn:
        match args.command:
            case "list":
                return {"identities": await commands.listing(conn, listed)}
            case "show":
                return await commands.show(conn, args.name, listed)
            case "add":
                return await commands.add(conn, args.name, listed)
            case "disable":
                return await commands.disable(conn, args.name, listed)
            case "enable":
                # What it will read, before it is switched on.
                shown = await commands.show(conn, args.name, listed)
                written = await commands.enable(conn, args.name, args.expected, listed)
                return {**written, "sources": shown["sources"], "principals": shown["principals"]}
            case _:
                return await commands.change(
                    conn, args.name, _SETS[args.command], args.values, listed
                )


def _say(fields: commands.Fields, args: argparse.Namespace, out: TextIO) -> None:
    lines: list[str] = []
    if args.json:
        lines = [as_json(fields)]
    elif args.command == "list":
        found: Any = fields["identities"]
        lines = [as_json(each) for each in found]
    else:
        lines = text_lines(fields)
        if args.command == "add":
            lines.append(SIGN_IN_TEXT)
    for line in lines:
        print(line, file=out)


def _refuse(code: str, args: argparse.Namespace, out: TextIO) -> None:
    commands.logger.info("refused", extra={"fields": {"code": code}})
    text = REFUSALS[code]
    print(as_json({"refused": text, "code": code}) if args.json else f"refused: {text}", file=out)


def _run(args: argparse.Namespace, out: TextIO) -> int:
    try:
        settings = Settings()
        configure(settings)
        _say(asyncio.run(_execute(args, settings)), args, out)
        return OK
    except commands.Refused as refused:
        _refuse(refused.code, args, out)
        return REFUSED
    except commands.NotEnded as left:
        _say(left.done, args, out)
        print(NOT_ENDED_TEXT.format("Written", left.error), file=sys.stderr)
        return FAILED
    except identity_commands.NotEnded as left:  # no answer says "disabled"
        if left.unknown:
            _refuse(commands.UNKNOWN, args, out)
        print(NOT_OFF_TEXT.format(left.error), file=sys.stderr)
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
