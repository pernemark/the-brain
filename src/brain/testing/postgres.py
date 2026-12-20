"""A fresh PostgreSQL database per test session, with every migration applied.

``temporary_database`` creates ``brain_test_<random>`` on the server named by
``BRAIN_TEST_DATABASE_URL``, optionally applies ``migrations/``, and drops it afterwards (the URL's
role needs ``CREATEDB``). Tests never share rows: use a transaction that is rolled back
(``rolled_back_connection``) or a database of their own.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from brain.core.migrate import upgrade
from brain.testing.netguard import check_conninfo

MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"


def with_database(base_url: str, name: str) -> str:
    """``base_url`` pointing at database ``name`` (a conninfo string)."""
    return make_conninfo(make_conninfo(base_url), dbname=name)


def _admin(base_url: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(check_conninfo(base_url), autocommit=True, connect_timeout=5)


@contextmanager
def temporary_database(base_url: str, *, migrate: bool = True) -> Iterator[str]:
    """Create ``brain_test_<random>``, yield its conninfo, drop it on exit."""
    check_conninfo(base_url)  # before CREATE DATABASE and before any connection
    name = f"brain_test_{secrets.token_hex(8)}"
    ident = sql.Identifier(name)
    with _admin(base_url) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
    try:
        url = with_database(base_url, name)
        if migrate:
            upgrade(MIGRATIONS, url)
        yield url
    finally:
        with _admin(base_url) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(ident))


@contextmanager
def rolled_back_connection(url: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """A connection whose work is rolled back at the end, so no row outlives the test."""
    with psycopg.connect(check_conninfo(url), connect_timeout=5) as conn:
        try:
            yield conn
        finally:
            conn.rollback()


def database_name(url: str) -> str:
    return str(conninfo_to_dict(url)["dbname"])
