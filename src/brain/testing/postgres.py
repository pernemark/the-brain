"""A fresh PostgreSQL database per test session, with every migration applied.

``temporary_database`` creates ``brain_test_<random>`` on the server named by
``BRAIN_TEST_DATABASE_URL`` and drops it afterwards (the URL's role needs ``CREATEDB``). A migrated
database is a copy of a template, ``brain_test_tmpl_<random>``, that a process makes by running
``migrations/`` once for each server and user, and drops when it ends (M12-58). A killed process
leaves it. Tests never share rows: use a transaction that is rolled back
(``rolled_back_connection``) or a database of their own.
"""

from __future__ import annotations

import atexit
import os
import secrets
import sys
import threading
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


def with_user(url: str, user: str, password: str) -> str:
    """``url`` as another login user."""
    return check_conninfo(make_conninfo(url, user=user, password=password))


def with_search_path(url: str, schema: str) -> str:
    """``url`` with sessions that look names up in ``schema`` first."""
    return check_conninfo(make_conninfo(url, options=f"-c search_path={schema}"))


def with_port(url: str, port: int) -> str:
    """``url`` on another port of the same host."""
    return check_conninfo(make_conninfo(url, port=port))


def _admin(base_url: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(check_conninfo(base_url), autocommit=True, connect_timeout=5)


def _drop(base_url: str, name: str) -> None:
    """Drop a database that a test may still be connected to.

    ``FORCE`` ends its sessions, but the server refuses it to a login that is no superuser while an
    autovacuum worker is in there. Without it the server ends such a worker itself."""
    drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
    with _admin(base_url) as admin:
        try:
            admin.execute(drop)
        except psycopg.errors.InsufficientPrivilege:
            _drop_unused(admin, name)


def _drop_unused(admin: psycopg.Connection[tuple[object, ...]], name: str) -> None:
    """Drop a database that nobody is connected to, as is every template. The server ends the
    autovacuum workers in it, for any login, and waits up to five seconds for who is leaving."""
    admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


def _drop_template(base_url: str, name: str) -> None:
    with _admin(base_url) as admin:
        _drop_unused(admin, name)


# The templates of this process: what they are for -> (the process that made it, URL, name).
_templates: dict[tuple[object, ...], tuple[int, str, str]] = {}
_templates_lock = threading.Lock()


def _template_key(base_url: str) -> tuple[object, ...]:
    """What one template serves: everything in ``base_url`` but the database, and the migrations."""
    parts = conninfo_to_dict(base_url)
    parts.pop("dbname", None)
    return (MIGRATIONS, *sorted(parts.items()))


def _template(base_url: str) -> str:
    """The name of the migrated database that databases of ``base_url`` are copied from.

    Made at the first call. Nobody gets its address and it accepts no connection, so no test can
    change what the next one starts from.
    """
    key = _template_key(base_url)
    with _templates_lock:
        if key not in _templates:
            name = f"brain_test_tmpl_{secrets.token_hex(8)}"
            ident = sql.Identifier(name)
            with _admin(base_url) as admin:
                admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
            try:
                upgrade(MIGRATIONS, with_database(base_url, name))
                with _admin(base_url) as admin:
                    closed = sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false")
                    admin.execute(closed.format(ident))
            except BaseException:
                _drop_template(base_url, name)
                raise
            _templates[key] = (os.getpid(), base_url, name)
        return _templates[key][2]


def drop_templates() -> None:
    """Drop the templates this process made (also run when it ends); the next call makes anew.

    A role that made one cannot be dropped before this. A forked child leaves its parent's alone.
    """
    with _templates_lock:
        for key, (pid, base_url, name) in list(_templates.items()):
            if pid == os.getpid():
                try:
                    _drop_template(base_url, name)
                except psycopg.Error:
                    print(f"could not drop the template database {name}", file=sys.stderr)
            del _templates[key]


atexit.register(drop_templates)


@contextmanager
def temporary_database(base_url: str, *, migrate: bool = True) -> Iterator[str]:
    """Create ``brain_test_<random>``, yield its conninfo, drop it on exit."""
    check_conninfo(base_url)  # before CREATE DATABASE and before any connection
    name = f"brain_test_{secrets.token_hex(8)}"
    create = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
    if migrate:
        create += sql.SQL(" TEMPLATE {}").format(sql.Identifier(_template(base_url)))
    with _admin(base_url) as admin:
        admin.execute(create)
    try:
        yield with_database(base_url, name)
    finally:
        _drop(base_url, name)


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
