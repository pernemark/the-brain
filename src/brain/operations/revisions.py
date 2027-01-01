"""Entry point: ``python -m brain.operations.revisions``, by which an operator counts and removes
the stored copies of earlier revisions of one item (M12-111, ``docs/developer-commands.md``,
"Removing an earlier revision"). What it removes cannot be brought back from here.

The result goes to stdout, log records to stderr. Neither holds a title, text or hash. Exit codes:
0 done; 1 something is left, or a store or the database failed (the same command finishes it);
2 usage or settings; 3 refused, with nothing changed.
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

from pydantic import ValidationError

from brain.config import Settings
from brain.core import log as core_log
from brain.operations import revisions_calc as calc
from brain.operations import revisions_run as run

DONE, LEFT, USAGE, REFUSED = 0, 1, 2, 3
NOT_REACHED: Final = (
    "Not reached by this: the source and its history; the Git mirror, until it is made anew; "
    "clones, backups and old versions of the bucket; whoever has already read it. A password "
    "that was in a file must be changed; removing the copy is no cure."
)
SHARED: Final = (
    "The same bytes are held by other revisions, of this or another item, and stay readable there."
)
WAITS_FOR: Final = (
    "What was made of them waits for a job of kind `{}`: it has to run to its end first, for "
    "which the worker has to run."
)
NOT_A_BAN: Final = (
    "If the source reports a removed revision as current again, it is fetched and stored as new."
)


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog="python -m brain.operations.revisions",
        description="Count and remove the stored copies of earlier revisions of one item.",
        allow_abbrev=False,
    )
    commands = made.add_subparsers(dest="command", required=True)
    for name, text in (("count", "list the earlier revisions"), ("remove", "remove them")):
        command = commands.add_parser(name, help=text, allow_abbrev=False)
        command.add_argument("--source", required=True, help="the name of the source")
        command.add_argument("--item", required=True, help="the external id of the item")
        command.add_argument("--json", action="store_true", help="print one JSON object")
        if name == "remove":
            which = command.add_mutually_exclusive_group(required=True)
            which.add_argument("--revision", action="append", type=UUID, help="may be repeated")
            which.add_argument("--all-earlier", action="store_true", help="all but the current")
            command.add_argument("--expected", required=True, help="the digest of the count")
    return made


def _counted(report: dict[str, Any]) -> list[str]:
    lines = [
        f"{each['id']}  {each['state']}  fetched {each['fetched_at']}  "
        f"bytes {'unknown' if each['size'] is None else each['size']}  "
        f"held also by {each['shared']}  source revision {each['source_revision']!r}"
        for each in report["revisions"]
    ]
    if not lines:
        return ["No earlier revision."]
    if report["more"]:
        lines.append(f"{report['more']} more are not shown.")
    if any(each["shared"] for each in report["revisions"]):
        lines.append(SHARED)
    return [*lines, f"digest {report['digest']}", NOT_REACHED, NOT_A_BAN]


def _removed(report: dict[str, Any]) -> list[str]:
    lines = [f"removed {each}" for each in report["removed"]]
    lines += [f"not finished {each}" for each in report["unfinished"]]
    if report["unfinished"]:
        when = report["waits_until"]
        again = "" if when is None else f" after {when}"
        if report["waits_for"] is not None:
            lines.append(WAITS_FOR.format(report["waits_for"]))
        lines.append(f"Nobody can read them. Run the same command again{again} to finish.")
    if not lines:
        return ["Nothing to remove."]
    if report["held_elsewhere"]:
        lines.append(f"{SHARED} Revisions that hold them: {report['held_elsewhere']}.")
    return [*lines, NOT_REACHED, NOT_A_BAN]


async def execute(settings: Settings, args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "count":
        return (await run.count(settings, args.source, args.item)).report()
    done = await run.remove(settings, args.source, args.item, args.revision, args.expected)
    return done.report()


def _run(args: argparse.Namespace) -> tuple[int, str]:
    """The exit code and what goes to stdout."""
    try:
        settings = Settings()
    except ValidationError as error:
        print(f"revisions: invalid settings, {error.error_count()} problem(s)", file=sys.stderr)
        return USAGE, ""
    core_log.configure(settings)
    try:
        report = asyncio.run(execute(settings, args))
    except calc.Refused as refused:
        again = "" if refused.until is None else f", from {refused.until}"
        print(f"refused: {refused.code}{again}; nothing was changed", file=sys.stderr)
        return REFUSED, json.dumps({"refused": refused.code}) if args.json else ""
    except Exception as error:  # its text may hold data
        print(
            f"revisions: {type(error).__name__}; the same command finishes what was begun",
            file=sys.stderr,
        )
        return LEFT, ""
    code = LEFT if report.get("unfinished") else DONE
    if args.json:
        return code, json.dumps(report, sort_keys=True)
    lines = _counted(report) if args.command == "count" else _removed(report)
    return code, "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry; the exit code."""
    args = parser().parse_args(argv)  # exits 2 on a usage error
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        code, text = _run(args)
    if text:
        print(text, file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
