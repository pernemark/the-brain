"""Database roles of a test's own (M12-36): the six and a login user of each, on the test server.

Roles belong to the cluster, so every name has a random prefix and two runs do not meet. They are
dropped at the end, also after a failure; whatever holds a right for them (the test's database) has
to be gone by then, so a database is made inside :func:`role_set`. Synthetic data only.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from brain.core.migrate import upgrade
from brain.operations import database_roles
from brain.operations.database_grants_policy import Role
from brain.testing import services
from brain.testing.netguard import check_conninfo
from brain.testing.postgres import MIGRATIONS, database_name, temporary_database

Conn = psycopg.Connection[Any]


@dataclass(frozen=True)
class RoleSet:
    prefix: str
    password: str

    def role(self, role: Role | str) -> str:
        return f"{self.prefix}_{role}"

    def user(self, role: Role | str) -> str:
        """The login user that is a member of the role and of nothing else."""
        return f"{self.prefix}_{role}_user"

    def url(self, url: str, role: Role | str) -> str:
        """``url`` as the login user of ``role``."""
        return make_conninfo(url, user=self.user(role), password=self.password)


def execute(conn: Conn, query: str, *names: str) -> None:
    """A statement of a test, ``names`` put in as identifiers."""
    conn.execute(sql.SQL(query).format(*map(sql.Identifier, names)))


@contextmanager
def role_set() -> Iterator[RoleSet]:
    made = RoleSet(f"t{secrets.token_hex(6)}", secrets.token_hex(16))
    base = services.database_url()
    with psycopg.connect(base, autocommit=True) as admin:
        try:
            for role in Role:
                execute(admin, "CREATE ROLE {} NOLOGIN", made.role(role))
                admin.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                        sql.Identifier(made.user(role)),
                        sql.Literal(made.password),
                        sql.Identifier(made.role(role)),
                    )
                )
            yield made
        finally:
            names = admin.execute(
                "SELECT rolname FROM pg_roles WHERE starts_with(rolname, %s)", (made.prefix,)
            ).fetchall()
            if names:
                listed = sql.SQL(", ").join(sql.Identifier(name) for (name,) in names)
                admin.execute(sql.SQL("DROP ROLE {}").format(listed))


@contextmanager
def granted_database(roles: RoleSet) -> Iterator[str]:
    """A migrated database after ``apply``."""
    with temporary_database(services.database_url()) as url:
        assert database_roles.execute("apply", roles.prefix, conninfo=url) == []
        yield url


def command_environment(url: str, directory: Any, **more: str) -> dict[str, str]:
    """The variables of a process that connects as the user of ``url``; its password is a file."""
    parts = conninfo_to_dict(check_conninfo(url))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "database_password").write_text(f"{parts.get('password', '')}\n")
    kept = {key: value for key, value in os.environ.items() if not key.startswith("BRAIN_")}
    return {
        **kept,
        "BRAIN_SECRETS_DIR": str(directory),
        "BRAIN_DATABASE_HOST": str(parts["host"]),
        "BRAIN_DATABASE_PORT": str(parts["port"]),
        "BRAIN_DATABASE_NAME": str(parts["dbname"]),
        "BRAIN_DATABASE_USER": str(parts["user"]),
        **more,
    }


def acl(conn: Conn) -> Sequence[Any]:
    """Every access list of the platform's schema and every default privilege, to compare."""
    return conn.execute(
        "SELECT 'c', oid::bigint, relacl::text FROM pg_class "
        "WHERE relnamespace = current_schema()::regnamespace "
        "UNION ALL SELECT 'a', attrelid::bigint * 10000 + attnum, attacl::text FROM pg_attribute "
        "WHERE attacl IS NOT NULL "
        "UNION ALL SELECT 'p', oid::bigint, proacl::text FROM pg_proc "
        "WHERE pronamespace = current_schema()::regnamespace "
        "UNION ALL SELECT 'n', oid::bigint, nspacl::text FROM pg_namespace "
        "WHERE nspname = current_schema() "
        "UNION ALL SELECT 'd', oid::bigint, defaclacl::text FROM pg_default_acl ORDER BY 1, 2"
    ).fetchall()


@contextmanager
def owned_database(roles: RoleSet) -> Iterator[tuple[str, str]]:
    """A migrated database whose tables belong to a role that is no superuser, and that role."""
    base, owner = services.database_url(), f"{roles.prefix}_owner"
    with temporary_database(base, migrate=False) as url:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(owner), sql.Literal(roles.password)
                )
            )
            execute(admin, "ALTER DATABASE {} OWNER TO {}", database_name(url), owner)
        upgrade(MIGRATIONS, make_conninfo(url, user=owner, password=roles.password))
        yield url, owner
