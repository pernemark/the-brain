"""No type of the session stands in for one that a trigger function uses (M13-24 criterion 9,
migration 0034). Real PostgreSQL, synthetic data; every statement runs as the owner of the tables.

Only ``operator_requests_guard`` names a type in its body (``NEW.steps::text``), so it alone is got
round without the migration. No type gets round ``sources_refuse_unconfirmed``, which only raises,
or ``service_identity_rows_new_token``, which assigns the result of a function: their tests hold
that they refuse and renew as before, with such types there.

Mutations, each red: ``pg_temp`` left out of one function of 0034; 0034 left out."""

from __future__ import annotations

import shutil
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import IntegrityConstraintViolation

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.operator_request_support import AConn, put, rows, source

pytestmark = pytest.mark.anyio

NEW = "0034_function_search_path"
NEEDS_NONE = {
    "permission_evidence_refuse_update": "it only raises, and names no table and no type",
}
THREE = (
    "operator_requests_guard",
    "service_identity_rows_new_token",
    "sources_refuse_unconfirmed",
)
STEPS = """'[{"action": "disable"}]'::pg_catalog.jsonb"""


async def shadow(conn: AConn) -> None:
    """A type in ``pg_temp`` with the name of one of ``pg_catalog``, and other values."""
    for name, base in (("text", "pg_catalog.varchar(1)"), ("uuid", "pg_catalog.text")):
        await conn.execute(f"CREATE DOMAIN pg_temp.{name} AS {base}")


async def test_what_a_request_asks_for_stays_with_a_type_of_the_session(
    requests_conn: AConn,
) -> None:
    conn = requests_conn
    number = await put(conn, "waiting")
    # Read with the full name: the statements of the session find the type of `pg_temp` first too.
    read = "SELECT steps::pg_catalog.text FROM operator_requests"
    before = await rows(conn, read)
    await shadow(conn)
    with pytest.raises(IntegrityConstraintViolation):
        async with conn.transaction():
            await conn.execute(
                f"UPDATE operator_requests SET steps = {STEPS} WHERE number = %s", (number,)
            )
    assert await rows(conn, read) == before


async def test_a_source_does_not_become_unconfirmed_with_a_type_of_the_session(
    requests_conn: AConn,
) -> None:
    conn = requests_conn
    id_ = await source(conn)
    await shadow(conn)
    with pytest.raises(IntegrityConstraintViolation):
        async with conn.transaction():
            await conn.execute("UPDATE sources SET unconfirmed = true WHERE id = %s", (id_,))


async def test_a_row_of_an_identity_gets_a_new_token_with_a_type_of_the_session(
    requests_conn: AConn,
) -> None:
    conn = requests_conn
    await conn.execute("INSERT INTO service_identities (name) VALUES ('synthetic-reader')")
    await conn.execute(
        "INSERT INTO service_identity_principals (name, principal) "
        "VALUES ('synthetic-reader', 'github:synthetic')"
    )
    read = "SELECT token::pg_catalog.text FROM service_identity_principals"
    before = await rows(conn, read)
    await shadow(conn)
    await conn.execute("UPDATE service_identity_principals SET principal = principal")
    assert await rows(conn, read) != before


async def test_every_function_of_the_schema_ends_its_path_in_pg_temp(requests_conn: AConn) -> None:
    found = await rows(
        requests_conn,
        "SELECT p.proname, p.proconfig FROM pg_proc p "
        "JOIN pg_language l ON l.oid = p.prolang "
        "JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE l.lanname = 'plpgsql' AND n.nspname = current_schema()",
    )
    paths = {
        name: [each for each in config or [] if each.startswith("search_path=")]
        for name, config in found
    }
    assert set(THREE) | set(NEEDS_NONE) <= set(paths)
    without = {
        name
        for name, path in paths.items()
        if not path or path[0].removeprefix("search_path=").split(", ")[-1] != "pg_temp"
    }
    assert without == set(NEEDS_NONE)


def test_an_upgrade_with_rows_in_the_three_tables(
    empty_database_url: str, tmp_path: Path
) -> None:
    before = tmp_path / "migrations"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("[0-9]*.sql")):
        if path.stem < NEW:
            shutil.copy(path, before)
    upgrade(before, empty_database_url)
    tables = ("sources", "operator_requests", "service_identity_principals")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute("INSERT INTO sources (name, connector_type) VALUES ('synthetic', 'web')")
        conn.execute(
            "INSERT INTO operator_requests (channel, asked_by, asked_at, expires_at, steps, "
            "needs_person, performer, state) VALUES ('mcp', 'synthetic', now(), "
            """now() + interval '1 hour', '[{"action": "rebuild_index"}]', true, 'console', """
            "'waiting')"
        )
        conn.execute("INSERT INTO service_identities (name) VALUES ('synthetic-reader')")
        conn.execute(
            "INSERT INTO service_identity_principals (name, principal) "
            "VALUES ('synthetic-reader', 'github:synthetic')"
        )
        held = [conn.execute(f"SELECT to_jsonb(t) FROM {t} t").fetchall() for t in tables]
        assert all(len(each) == 1 for each in held)

        assert upgrade(MIGRATIONS, empty_database_url)[0] == NEW

        assert [conn.execute(f"SELECT to_jsonb(t) FROM {t} t").fetchall() for t in tables] == held
