"""M13-16 criterion 7: ``apply`` and ``check`` know the table of the operator requests, and no role
may do anything with it yet. The items that use it give the first rights (M13-29). Real
PostgreSQL."""

from __future__ import annotations

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege, IntegrityConstraintViolation

from brain.operations import database_roles
from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import granted_database, role_set

STEPS = """'[{"action": "purge"}]'"""
INSERT = (
    "INSERT INTO operator_requests (channel, asked_by, asked_at, expires_at, steps, needs_person, "
    f"performer, state) VALUES ('mcp', 'operator-mcp', now(), now() + interval '1 day', {STEPS}, "
    "true, 'runner', 'waiting')"
)


def test_no_role_may_do_anything_with_the_table() -> None:
    with role_set() as roles, granted_database(roles) as url:
        with psycopg.connect(url, autocommit=True) as owner:
            owner.execute(INSERT.encode())
            columns = [
                name
                for (name,) in owner.execute(
                    "SELECT attname FROM pg_attribute WHERE attnum > 0 "
                    "AND attrelid = 'operator_requests'::regclass"
                )
            ]
            owner.execute("INSERT INTO sources (name, connector_type) VALUES ('one', 'web')")
        assert len(columns) == 18
        statements = [
            *(INSERT, "DELETE FROM operator_requests", "TRUNCATE operator_requests"),
            *(f"SELECT {column} FROM operator_requests" for column in columns),
            *(f"UPDATE operator_requests SET {column} = DEFAULT" for column in columns),
            *("SELECT count(*) FROM operator_requests", "SELECT FROM operator_requests FOR UPDATE"),
            "SELECT nextval('operator_requests_number_seq')",
            "SELECT last_value FROM operator_requests_number_seq",
            "ALTER TABLE operator_requests DISABLE TRIGGER ALL",
            "DROP TRIGGER operator_requests_guard ON operator_requests",
        ]
        for role in Role:
            with psycopg.connect(roles.url(url, role), autocommit=True) as conn:
                for statement in statements:
                    with pytest.raises(InsufficientPrivilege):
                        conn.execute(statement.encode())
        # Two roles write every column of a source, and neither brings the mark back.
        for role in (Role.CONSOLE, Role.OPERATOR):
            with (
                psycopg.connect(roles.url(url, role), autocommit=True) as conn,
                pytest.raises(IntegrityConstraintViolation),
            ):
                conn.execute("UPDATE sources SET unconfirmed = true")
        assert database_roles.execute("check", roles.prefix, conninfo=url) == []
