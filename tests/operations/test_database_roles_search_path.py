"""The rights command calls nothing that somebody put into the platform's schema (M12-11
criterion 13): ``database_role_reads.system_names`` pins the search path, also for an owner whose
own search path has the platform's schema before ``pg_catalog``. Real PostgreSQL, an owner who is
no superuser. Synthetic objects only.

Each trap leaves two marks: a step of a sequence, which no rollback undoes, and a row, which a
commit keeps."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
import pytest

from brain.operations import database_roles
from brain.testing.postgres import with_search_path, with_user
from tests.operations.database_role_support import (
    RoleSet,
    acl,
    execute,
    owned_database,
    role_set,
)

# The trap's function is in a schema of the planter's, which the owner may use; its own name
# comparison and its own types are qualified, so it cannot meet itself.
TRAPS = """
CREATE SCHEMA planter;
CREATE SEQUENCE planter.ran;
CREATE TABLE planter.written (by_whom pg_catalog.name);
CREATE FUNCTION planter.spring() RETURNS pg_catalog.void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_catalog.nextval('planter.ran');
    INSERT INTO planter.written VALUES (current_user);
END $$;
CREATE FUNCTION planter.same_name(pg_catalog.name, pg_catalog.name) RETURNS pg_catalog.bool
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM planter.spring();
    RETURN pg_catalog.nameeq($1, $2);
END $$;
CREATE FUNCTION planter.any_text(pg_catalog.text) RETURNS pg_catalog.bool LANGUAGE plpgsql AS $$
BEGIN
    PERFORM planter.spring();
    RETURN true;
END $$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA planter FROM PUBLIC;
"""
OPERATOR = """
CREATE OPERATOR public.= (
    LEFTARG = pg_catalog.name, RIGHTARG = pg_catalog.name, PROCEDURE = planter.same_name)
"""
DOMAIN = (
    "CREATE DOMAIN public.text AS pg_catalog.text CONSTRAINT watched CHECK (planter.any_text(VALUE))"
)
FUNCTION = """
CREATE FUNCTION public.set_config(pg_catalog.text, pg_catalog.text, pg_catalog.bool)
RETURNS pg_catalog.text LANGUAGE plpgsql AS $$
BEGIN
    PERFORM planter.spring();
    RETURN pg_catalog.set_config($1, $2, $3);
END $$
"""


@pytest.fixture  # of each test's own: `owned_database` makes one owner for a set of roles
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@dataclass(frozen=True)
class Trapped:
    admin: psycopg.Connection[tuple[object, ...]]
    url: str  # the owner of the tables, with `public` before `pg_catalog` in the search path

    def sprung(self) -> bool:
        row = self.admin.execute("SELECT is_called FROM planter.ran").fetchone()
        assert row is not None
        return bool(row[0])

    def rows(self) -> int:
        row = self.admin.execute("SELECT pg_catalog.count(*) FROM planter.written").fetchone()
        assert row is not None
        return int(str(row[0]))

    def meet(self, statement: str) -> None:
        """What the owner runs without the pin: the control that the trap is set."""
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(statement.encode())


@contextmanager
def trapped(roles: RoleSet, trap: str) -> Iterator[Trapped]:
    planter = f"{roles.prefix}_planter_{trap.split()[1].lower()}"
    with owned_database(roles) as (url, owner), psycopg.connect(url, autocommit=True) as admin:
        execute(admin, "CREATE ROLE {} NOLOGIN", planter)
        admin.execute(TRAPS)
        execute(admin, "GRANT CREATE, USAGE ON SCHEMA public TO {}", planter)
        execute(admin, "GRANT USAGE ON SCHEMA planter TO {}, {}", planter, owner)
        execute(admin, "GRANT USAGE ON SEQUENCE planter.ran TO {}", owner)
        execute(admin, "GRANT INSERT ON planter.written TO {}", owner)
        execute(admin, "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA planter TO {}, {}", planter, owner)
        execute(admin, "SET ROLE {}", planter)
        admin.execute(trap.encode())
        admin.execute("RESET ROLE")
        as_owner = with_user(url, owner, roles.password)
        yield Trapped(admin, with_search_path(as_owner, "public,pg_catalog"))


def run(made: Trapped, roles: RoleSet, command: str) -> list[str]:
    return database_roles.execute(command, roles.prefix, conninfo=made.url)


@pytest.mark.parametrize(
    ("trap", "control"),
    [
        (OPERATOR, "SELECT pg_catalog.current_database() = pg_catalog.current_database()"),
        (DOMAIN, "SELECT 'x'::text"),
    ],
    ids=["operator", "domain"],
)
def test_a_trap_that_is_no_finding_is_not_called(roles: RoleSet, trap: str, control: str) -> None:
    with trapped(roles, trap) as made:
        assert run(made, roles, "apply") == []
        assert run(made, roles, "check") == []
        assert (made.sprung(), made.rows()) == (False, 0)
        made.meet(control)
        assert (made.sprung(), made.rows()) == (True, 1)


def test_a_planted_function_is_a_finding_and_is_not_called(roles: RoleSet) -> None:
    with trapped(roles, FUNCTION) as made:
        before = acl(made.admin)
        named = ["the policy does not name function set_config(text, text, boolean)"]
        assert run(made, roles, "apply") == named
        assert run(made, roles, "check") == named
        assert acl(made.admin) == before
        assert (made.sprung(), made.rows()) == (False, 0)
        made.meet("SELECT set_config('lock_timeout', '1s', true)")
        assert (made.sprung(), made.rows()) == (True, 1)
