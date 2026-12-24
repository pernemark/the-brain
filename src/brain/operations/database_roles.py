"""Entry point: ``python -m brain.operations.database_roles apply|check [--prefix brain]``: the
rights of the platform's six database roles (``docs/work/M12-36.md``;
``docs/developer-commands.md``, "Database roles").

Run it as the owner of the tables, after each ``brain.core.migrate upgrade``. ``apply`` takes every
right on the schema and on what is in it from the six roles and from ``PUBLIC``, gives what
``database_grants_policy`` says, and ends with the check, in one transaction: a right that it cannot
take back is refused, never passed over. ``check`` changes nothing. Neither creates a role.

The check is closed: it reads every way in which PostgreSQL gives a right (memberships, attributes,
ownership, access lists), and what ``database_access_policy`` does not expect is a finding.

Findings go to stdout and name roles, objects, attributes and rights only. Exit codes: 0 applied, or
nothing found; 1 the database failed; 2 usage, settings or a server older than PostgreSQL 16;
3 a role is missing or a difference was found, with nothing changed.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from typing import Any, Final

import psycopg
from psycopg import sql
from pydantic import ValidationError

from brain.config import MissingSecret, Settings
from brain.core.db import connection_kwargs
from brain.core.migrate import LOCK_KEY, LOCK_TIMEOUT
from brain.operations import database_access_policy as policy
from brain.operations import database_role_reads as reads
from brain.operations.database_grants_policy import EVERY, FUNCTIONS, SEQUENCES, TABLES, Role

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
MINIMUM_SERVER: Final = 160000  # memberships say what they allow
PREFIX: Final = re.compile(r"[a-z][a-z0-9_]{0,30}")
_EVERYTHING: Final = ("ALL TABLES", "ALL SEQUENCES", "ALL ROUTINES")
_DEFAULTS: Final = {
    "r": "TABLES",
    "S": "SEQUENCES",
    "f": "ROUTINES",
    "T": "TYPES",
    "n": "SCHEMAS",
}


class OldServer(Exception):
    """The server is older than PostgreSQL 16."""


def role_names(prefix: str) -> dict[str, Role]:
    return {f"{prefix}_{role}": role for role in Role}


def _unready(conn: reads.Conn, schema: str, roles: dict[str, Role]) -> list[str]:
    """What stops both commands: a role or an object that is not there, or that nobody named."""
    there = {subject.name for subject in reads.subjects(conn, roles).values()}
    missing = [f"the role {name} does not exist" for name in roles if name not in there]
    return missing + policy.of_objects(reads.objects(conn, schema))


def _differences(conn: reads.Conn, schema: str, roles: dict[str, Role]) -> list[str]:
    """Decision 5's check, whole: every way, every subject, every list."""
    named = reads.subjects(conn, roles)
    subjects = {subject.name: subject for subject in named.values()}
    entries = reads.entries(conn, named)
    database = reads.database(conn)
    return [
        *policy.of_memberships(reads.memberships(conn, list(named)), subjects),
        *policy.of_attributes(subjects.values()),
        *(f"{owner} owns {what}" for owner, what in reads.owned(conn, list(named))),
        *(
            f"the access lists of {column} are not known to this command"
            for column in reads.unknown_acl_columns(conn)
        ),
        *(
            f"{entry.grantee or 'PUBLIC'} has {entry.privilege}"
            f"{' with grant option' if entry.grant_option else ''}"
            f" on {reads.described(conn, entry.address)}"
            for entry in entries
            if not policy.is_expected(entry, schema=schema, database=database, subjects=subjects)
        ),
        *policy.missing(entries, schema=schema, subjects=subjects),
    ]


def _take_back(conn: reads.Conn, schema: str, roles: dict[str, Role]) -> None:
    """Every right on the schema and what is in it, and the running role's default privileges,
    from the six roles and ``PUBLIC``."""
    where = sql.Identifier(schema)
    six = [sql.Identifier(name) for name in roles]
    everybody = sql.SQL(", ").join([sql.SQL("PUBLIC"), *six])
    conn.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM {} CASCADE").format(where, everybody))
    for what in _EVERYTHING:
        conn.execute(
            sql.SQL("REVOKE ALL ON {} IN SCHEMA {} FROM {} CASCADE").format(
                sql.SQL(what), where, everybody
            )
        )
    # PUBLIC keeps USAGE on types: the check expects it (decision 5).
    for name in reads.types_granted(conn, schema, list(roles)):
        conn.execute(
            sql.SQL("REVOKE ALL ON TYPE {}.{} FROM {} CASCADE").format(
                where, sql.Identifier(name), sql.SQL(", ").join(six)
            )
        )
    for kind, inside, grantee in reads.own_defaults(conn, list(roles)):
        conn.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES {} REVOKE ALL ON {} FROM {} CASCADE").format(
                sql.SQL("" if inside is None else "IN SCHEMA {}").format(
                    *([] if inside is None else [sql.Identifier(inside)])
                ),
                sql.SQL(_DEFAULTS[kind]),
                sql.SQL("PUBLIC") if grantee is None else sql.Identifier(grantee),
            )
        )


def _give(conn: reads.Conn, schema: str, roles: dict[str, Role]) -> None:
    """Exactly the policy's rights."""
    where = sql.Identifier(schema)
    names = {role: sql.Identifier(name) for name, role in roles.items()}
    conn.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(where, sql.SQL(", ").join(names.values()))
    )
    for table, held in TABLES.items():
        for role, rights in held.items():
            for privilege, columns in rights.items():
                listed = sql.SQL(", ").join(sql.Identifier(c) for c in columns)
                what = sql.SQL("" if columns == EVERY else " ({})")
                conn.execute(
                    sql.SQL("GRANT {}{} ON TABLE {}.{} TO {}").format(
                        sql.SQL(privilege),
                        what.format(listed),
                        where,
                        sql.Identifier(table),
                        names[role],
                    )
                )
    for sequence, holders in SEQUENCES.items():
        for role in holders:
            conn.execute(
                sql.SQL("GRANT USAGE ON SEQUENCE {}.{} TO {}").format(
                    where, sql.Identifier(sequence), names[role]
                )
            )
    for function, holders in FUNCTIONS.items():
        name, _, arguments = function.partition("(")
        for role in holders:
            conn.execute(
                sql.SQL("GRANT EXECUTE ON FUNCTION {}.{}({} TO {}").format(
                    where, sql.Identifier(name), sql.SQL(arguments), names[role]
                )
            )


def check(conn: reads.Conn, prefix: str) -> list[str]:
    """Every difference from the policy, in the caller's transaction. Changes nothing."""
    if conn.info.server_version < MINIMUM_SERVER:
        raise OldServer
    roles = role_names(prefix)
    with reads.system_names(conn) as schema:
        return _unready(conn, schema, roles) or _differences(conn, schema, roles)


def apply(conn: reads.Conn, prefix: str) -> list[str]:
    """Give the roles the policy's rights, in the caller's transaction, and check. Whoever calls it
    rolls back when it returns a finding."""
    if conn.info.server_version < MINIMUM_SERVER:
        raise OldServer
    roles = role_names(prefix)
    with reads.system_names(conn) as schema:
        # The migrations' own lock: neither runs in the middle of the other.
        conn.execute("SELECT set_config('lock_timeout', %s, true)", (LOCK_TIMEOUT,))
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        if unready := _unready(conn, schema, roles):
            return unready
        _take_back(conn, schema, roles)
        _give(conn, schema, roles)
        return _differences(conn, schema, roles)


def execute(command: str, prefix: str, **connection: Any) -> list[str]:
    """One command in a transaction of its own; what was found, with nothing changed then."""
    with psycopg.connect(**connection, autocommit=True) as conn, conn.transaction():
        if command == "check":
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            return check(conn, prefix)
        found = apply(conn, prefix)
        if found:
            raise psycopg.Rollback
    return found


def _prefix(text: str) -> str:
    if PREFIX.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(f"not a prefix ({PREFIX.pattern})")
    return text


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog="python -m brain.operations.database_roles",
        description="Give the platform's database roles exactly their rights, or check them.",
        allow_abbrev=False,
    )
    sub = made.add_subparsers(dest="command", required=True)
    for name, text in (
        ("apply", "take every right from the roles and PUBLIC, give the policy's, then check"),
        ("check", "print each difference from the policy, change nothing"),
    ):
        command = sub.add_parser(name, help=text, description=text, allow_abbrev=False)
        command.add_argument(
            "--prefix", type=_prefix, default="brain", help="of the roles' names (default: brain)"
        )
    return made


def _say(text: str) -> None:
    print(f"database_roles: {text}", file=sys.stderr)


def _printable(text: str) -> str:
    """One line, whatever somebody named an object."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry; the exit code."""
    arguments = parser().parse_args(argv)  # exits 2 on a usage error
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        found = execute(arguments.command, arguments.prefix, **connection_kwargs(Settings()))
    except ValidationError as error:
        listed = error.errors(include_url=False, include_input=False, include_context=False)
        keys = ", ".join(".".join(map(str, each["loc"])) or "(settings)" for each in listed)
        _say(f"invalid settings: {keys}")
        return USAGE
    except MissingSecret as error:
        _say(str(error))
        return USAGE
    except OldServer:
        _say("needs PostgreSQL 16 or later")
        return USAGE
    except psycopg.Error as error:
        _say(f"database error ({type(error).__name__})")  # its text may hold connection data
        return FAILED
    for each in found:
        print(_printable(each))
    if found:
        _say(f"{len(found)} found, nothing changed")
        return REFUSED
    print("applied" if arguments.command == "apply" else "no difference")
    return OK


if __name__ == "__main__":
    sys.exit(main())
