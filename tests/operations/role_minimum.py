"""No grant is superfluous (M12-36 criterion 4): each right of a role is taken away alone, the
role's work (``role_work.py``) is run, and the server has to refuse something.

``python -m tests.operations.role_minimum worker`` prints a line for each right; it needs the
``BRAIN_TEST_*`` services. CI does it for ``api``, ``metrics`` and ``console``
(``test_role_minimum.py``); the other three write to every store and take minutes, so they are run
by hand when a grant or their code changes. Synthetic data only.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import psycopg
from psycopg import sql

from brain.operations.database_grants_policy import Role
from brain.operations.database_rights_policy import Right, rights
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.role_work import Place, Work, denials
from tests.operations.role_works import WORKS


def statement(right: Right, verb: str, role: str) -> sql.Composed:
    """``GRANT`` or ``REVOKE`` of the right alone."""
    schema = sql.Identifier("public")
    if right.kind == "schema":
        on: sql.Composable = sql.SQL("SCHEMA {}").format(schema)
    elif right.kind == "function":
        name, _, arguments = right.name.partition("(")
        on = sql.SQL("FUNCTION {}.{}({}").format(schema, sql.Identifier(name), sql.SQL(arguments))
    elif right.kind == "sequence":
        on = sql.SQL("SEQUENCE {}.{}").format(schema, sql.Identifier(right.name))
    else:
        on = sql.SQL("TABLE {}.{}").format(schema, sql.Identifier(right.name))
    column = sql.SQL("" if right.column is None else " ({})").format(
        *([] if right.column is None else [sql.Identifier(right.column)])
    )
    end = sql.SQL("TO" if verb == "GRANT" else "FROM")
    return sql.SQL("{} {}{} ON {} {} {}").format(
        *(sql.SQL(verb), sql.SQL(right.privilege), column, on, end, sql.Identifier(role))
    )


async def refused(work: Work, *, stop: bool = False) -> list[str]:
    """What the server refuses during the work; ``stop`` ends it at the first refusal."""
    with denials() as found:
        running = asyncio.ensure_future(work())
        while not running.done():
            await asyncio.wait({running}, timeout=0.05)
            if found and stop:
                running.cancel()
                stop = False
        error = None if running.cancelled() else running.exception()
    if error is not None and not found:
        raise error  # it failed for another reason, which says nothing
    return found


async def minimum(role: Role, say: Callable[[str], None] = lambda _: None) -> list[Right]:
    """The rights of ``role`` that its work does not miss."""
    spare = []
    stop = role not in (Role.OPERATOR, Role.PURGE)  # their work is in a thread, which goes on
    with (
        role_set() as roles,
        granted_database(roles) as url,
        tempfile.TemporaryDirectory() as directory,
        psycopg.connect(url, autocommit=True) as owner,
    ):
        name = roles.role(role)
        async with WORKS[role](Place(roles, url, Path(directory))) as work:
            assert await refused(work) == []  # with every right
            for right in sorted(rights(role), key=str):
                owner.execute(statement(right, "REVOKE", name))
                found = await refused(work, stop=stop)
                owner.execute(statement(right, "GRANT", name))
                say(f"{role}: {right}: {found[0] if found else 'NOT MISSED'}")
                if not found:
                    spare.append(right)
            assert await refused(work) == []  # and with every right again
    return spare


def main() -> int:
    made = argparse.ArgumentParser(description="Take each right of a database role away, alone.")
    made.add_argument("role", type=Role, choices=list(Role))
    spare = asyncio.run(minimum(made.parse_args().role, print))
    print(f"{len(spare)} superfluous")
    return 1 if spare else 0


if __name__ == "__main__":
    sys.exit(main())
