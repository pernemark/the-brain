"""What each role may do with the table of the operator requests (M13-16 criterion 7; M13-21
criterion 10; M13-22 criterion 7): the worker and the request runner carry them out and never
confirm one, the operator's commands empty a queue that a restore brought back
and end the requests that would undo what they switch off (M13-38), and nobody else has
a right. Real PostgreSQL, synthetic data."""

from __future__ import annotations

from typing import Any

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


ENDING = ("state", "started_at", "lease_until", "finished_at", "result", "failed_code")
EVERY_READING = (
    "SELECT count(*) FROM operator_requests",
    "SELECT FROM operator_requests FOR UPDATE",
)


def reads(*columns: str) -> set[str]:
    return {f"SELECT {column} FROM operator_requests" for column in columns}


def writes(*columns: str) -> set[str]:
    return {f"UPDATE operator_requests SET {column} = DEFAULT" for column in columns}


def outcome(conn: psycopg.Connection[Any], statement: str) -> type[psycopg.Error] | None:
    try:
        conn.execute(statement.encode())
    except psycopg.Error as error:
        return type(error)
    return None


def test_what_each_role_may_do_with_the_table() -> None:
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
        statements = {
            *(INSERT, "DELETE FROM operator_requests", "TRUNCATE operator_requests"),
            *(*reads(*columns), *writes(*columns), *EVERY_READING),
            "SELECT nextval('operator_requests_number_seq')",
            "SELECT last_value FROM operator_requests_number_seq",
            "ALTER TABLE operator_requests DISABLE TRIGGER ALL",
            "DROP TRIGGER operator_requests_guard ON operator_requests",
        }
        allowed: dict[Role, set[str]] = {
            # It asks too (M13-29), and writes what a person decided (M13-18).
            Role.CONSOLE: {
                *(INSERT, *reads(*columns), *writes(*ENDING), *EVERY_READING),
                *writes("decided_by", "decided_at"),
            },
            Role.WORKER: {*reads(*columns), *writes(*ENDING), *EVERY_READING},
            Role.PURGE: {*reads(*columns), *writes(*ENDING), *EVERY_READING},
            Role.OPERATOR: {
                # What the ending of requests looks at (M13-38), and never how one ended.
                *reads("number", "state", "steps", "source_id", "asked_by", "asked_at"),
                *reads("decided_by", "decided_at", "started_at", "lease_until"),
                *EVERY_READING,
                *writes("state", "started_at", "lease_until"),
            },
        }
        for role in Role:
            with psycopg.connect(roles.url(url, role), autocommit=True) as conn:
                refused = {s for s in statements if outcome(conn, s) is InsufficientPrivilege}
            assert statements - refused == allowed.get(role, set()), role
        # Two roles write every column of a source, and neither brings the mark back.
        for role in (Role.CONSOLE, Role.OPERATOR):
            with (
                psycopg.connect(roles.url(url, role), autocommit=True) as conn,
                pytest.raises(IntegrityConstraintViolation),
            ):
                conn.execute("UPDATE sources SET unconfirmed = true")
        assert database_roles.execute("check", roles.prefix, conninfo=url) == []


@pytest.mark.parametrize("role", [Role.WORKER, Role.PURGE, Role.OPERATOR])
def test_no_role_but_the_consoles_can_confirm(role: Role) -> None:
    with role_set() as roles, granted_database(roles) as url:
        with psycopg.connect(url, autocommit=True) as owner:
            owner.execute(INSERT.encode())
        with psycopg.connect(roles.url(url, role), autocommit=True) as conn:
            for state in ("queued", "rejected", "running", "done", "failed"):
                found = outcome(conn, f"UPDATE operator_requests SET state = '{state}'")
                assert found is not None
                assert issubclass(found, IntegrityConstraintViolation), state
                decided = f"state = '{state}', decided_by = 'operator', decided_at = now()"
                found = outcome(conn, f"UPDATE operator_requests SET {decided}")
                assert found is InsufficientPrivilege, state
            assert conn.execute("SELECT state FROM operator_requests").fetchall() == [("waiting",)]


@pytest.mark.parametrize("role", [Role.WORKER, Role.PURGE])
def test_what_they_read_of_the_identities(role: Role) -> None:
    with role_set() as roles, granted_database(roles) as url:
        with psycopg.connect(url, autocommit=True) as owner:
            owner.execute("INSERT INTO service_identities (name) VALUES ('operator')")
            columns = [
                name
                for (name,) in owner.execute(
                    "SELECT attname FROM pg_attribute WHERE attnum > 0 "
                    "AND attrelid = 'service_identities'::regclass"
                )
            ]
        with psycopg.connect(roles.url(url, role), autocommit=True) as conn:
            refused = {
                column
                for column in columns
                if outcome(conn, f"SELECT {column} FROM service_identities") is not None
            }
            assert set(columns) - refused == {"name", "enabled"}
            for statement in (
                "UPDATE service_identities SET enabled = true",
                "INSERT INTO service_identities (name) VALUES ('other')",
                "DELETE FROM service_identities",
                "SELECT FROM service_identities FOR UPDATE",
                "SELECT name FROM service_identity_principals",
                "SELECT name FROM service_identity_sources",
            ):
                assert outcome(conn, statement) is InsufficientPrivilege, statement
