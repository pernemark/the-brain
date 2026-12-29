"""The rights of ``brain_console`` for what a person confirms (``docs/work/M13-25.md`` criterion
13): the columns that are written, and no other write. What a reading identity holds is taken out
and put in as whole rows (``docs/work/M12-85.md``), and never updated. Real PostgreSQL, synthetic
data."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.errors import InsufficientPrivilege

from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import granted_database, role_set

WRITTEN = (
    "UPDATE collections SET retired_at = retired_at",
    "UPDATE service_identities SET enabled = enabled",
    "INSERT INTO service_identities (name, description, enabled) VALUES ('new', '', true)",
    "SELECT FROM collections FOR UPDATE",
    "SELECT FROM service_identities FOR UPDATE",
    "DELETE FROM service_identity_principals",
    "DELETE FROM service_identity_sources",
    "INSERT INTO service_identity_principals (name, principal) "
    "SELECT name, 'fake:group/a' FROM service_identities",
    "INSERT INTO service_identity_sources (name, source_id) "
    "SELECT name, gen_random_uuid() FROM service_identities WHERE false",
)
PRINCIPALS = "service_identity_principals"
SOURCES = "service_identity_sources"


def refused(conn: psycopg.Connection[Any], statement: str) -> bool:
    try:
        conn.execute(statement.encode())
    except InsufficientPrivilege:
        return True
    return False


def test_the_console_writes_those_columns_and_nothing_else() -> None:
    with role_set() as roles, granted_database(roles) as url:
        with psycopg.connect(url, autocommit=True) as owner:
            columns = {
                table: [
                    name
                    for (name,) in owner.execute(
                        "SELECT attname FROM pg_attribute WHERE attnum > 0 AND NOT attisdropped "
                        "AND attrelid = %s::regclass",
                        (table,),
                    )
                ]
                for table in ("collections", "service_identities", PRINCIPALS, SOURCES)
            }
        allowed = {("collections", "retired_at"), ("service_identities", "enabled")}
        others = [
            f"UPDATE {table} SET {column} = DEFAULT"
            for table, names in columns.items()
            for column in names
            if (table, column) not in allowed
        ]
        assert len(others) > 6
        others += [f"DELETE FROM {table}" for table in ("collections", "service_identities")]
        others += ["INSERT INTO collections DEFAULT VALUES"]
        with psycopg.connect(roles.url(url, Role.CONSOLE), autocommit=True) as conn:
            assert [each for each in WRITTEN if refused(conn, each)] == []
            assert [each for each in others if not refused(conn, each)] == []
