import psycopg

from brain.testing import services
from brain.testing.postgres import (
    database_name,
    rolled_back_connection,
    temporary_database,
    with_database,
)


def test_session_database_is_fresh_and_migrated(migrated_database_url: str) -> None:
    assert database_name(migrated_database_url).startswith("brain_test_")
    with psycopg.connect(migrated_database_url) as conn:
        # Every shipped migration, applied in order: the base first, later ones added by items.
        applied = conn.execute("SELECT version, name FROM schema_migrations ORDER BY 1").fetchall()
        assert applied[0] == (1, "base")
        assert [version for version, _ in applied] == list(range(1, len(applied) + 1))
        assert conn.execute("SELECT count(*) FROM brain_instance").fetchone() == (1,)


def test_rows_written_by_a_test_do_not_outlive_it(migrated_database_url: str) -> None:
    with rolled_back_connection(migrated_database_url) as conn:
        conn.execute("CREATE TABLE harness_scratch (x int)")
        conn.execute("INSERT INTO harness_scratch VALUES (1)")
    with psycopg.connect(migrated_database_url) as conn:
        found = conn.execute("SELECT to_regclass('harness_scratch')").fetchone()
        assert found == (None,)


def test_pg_conn_fixture_is_isolated_between_tests(
    pg_conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    assert pg_conn.execute("SELECT count(*) FROM brain_instance").fetchone() == (1,)
    pg_conn.execute("UPDATE brain_instance SET created_at = now() - interval '1 day'")


def test_pg_conn_does_not_see_the_previous_tests_update(
    pg_conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    row = pg_conn.execute("SELECT created_at > now() - interval '1 hour' FROM brain_instance")
    assert row.fetchone() == (True,)


def test_temporary_database_is_dropped_at_the_end() -> None:
    base = services.database_url()
    with temporary_database(base, migrate=False) as url:
        name = database_name(url)
        assert name != database_name(base)
        with psycopg.connect(base) as conn:
            assert conn.execute(
                "SELECT count(*) FROM pg_database WHERE datname = %s", (name,)
            ).fetchone() == (1,)
    with psycopg.connect(base) as conn:
        assert conn.execute(
            "SELECT count(*) FROM pg_database WHERE datname = %s", (name,)
        ).fetchone() == (0,)


def test_temporary_database_is_dropped_after_an_error() -> None:
    base = services.database_url()
    name = ""
    try:
        with temporary_database(base) as url:
            name = database_name(url)
            raise RuntimeError("test failure")
    except RuntimeError:
        pass
    with psycopg.connect(base) as conn:
        assert conn.execute(
            "SELECT count(*) FROM pg_database WHERE datname = %s", (name,)
        ).fetchone() == (0,)


def test_two_temporary_databases_have_different_names() -> None:
    base = services.database_url()
    with temporary_database(base, migrate=False) as a, temporary_database(base, migrate=False) as b:
        assert database_name(a) != database_name(b)


def test_with_database_keeps_the_other_connection_parts() -> None:
    url = with_database("postgresql://u:p@127.0.0.1:5432/first", "second")
    assert database_name(url) == "second"
    assert "127.0.0.1" in url
