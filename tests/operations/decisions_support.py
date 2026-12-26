"""``python -m brain.operations.decisions`` in the process, and a database that goes back
(``docs/work/M12-84.md``, ``docs/work/M12-97.md``). Real PostgreSQL, synthetic data only."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql

from brain.operations import decisions
from brain.operations.decisions_origin_calc import MEANS
from brain.testing import services
from brain.testing.netguard import check_conninfo
from brain.testing.postgres import database_name, with_database
from tests.operations.onboard_support import Desk, Outcome


async def run(desk: Desk, *argv: str, url: str | None = None) -> Outcome:
    """One command, on the database of ``url`` (the desk's own unless given)."""
    desk.setting("database_name", database_name(url or desk.url))
    desk.capsys.readouterr()
    try:
        code = await asyncio.to_thread(decisions.main, argv)
    except SystemExit as exit_:  # argparse
        code = int(exit_.code or 0)
    out, err = desk.capsys.readouterr()
    return Outcome(code, out, err)


async def saved(desk: Desk, name: str = "decisions.json", *, url: str | None = None) -> Path:
    """What ``save`` prints, in a file."""
    found = await run(desk, "save", url=url)
    assert (found.code, found.err) == (0, ""), found.err
    path = desk.tmp / name
    path.write_text(found.out, encoding="utf-8")
    return path


def told(found: Outcome) -> tuple[str, list[str]]:
    """What ``compare`` printed: the word about the file, and the lines of the differences."""
    first, *lines = found.out.splitlines()
    word, made, means = first.split("\t")
    assert made.startswith("made: ")
    name = word.removeprefix("file: ")
    assert means == f"means: {MEANS[name]}"
    return name, lines


@contextmanager
def backup_of(url: str) -> Iterator[str]:
    """A copy of the database as it is now. Nobody may be connected to it at this moment."""
    base = services.database_url()
    name = f"brain_test_{secrets.token_hex(8)}"
    made = sql.Identifier(name)
    with psycopg.connect(check_conninfo(base), autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                made, sql.Identifier(database_name(url))
            )
        )
        try:
            yield with_database(base, name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(made))
