import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.core import migrate
from brain.core.migrate import MigrationError, discover, upgrade
from brain.testing.postgres import MIGRATIONS

REPO = Path(__file__).resolve().parents[2]


def write(directory: Path, name: str, sql: str) -> None:
    (directory / name).write_text(sql)


@pytest.fixture
def mdir(tmp_path: Path) -> Path:
    directory = tmp_path / "migrations"
    directory.mkdir()
    write(directory, "0001_first.sql", "CREATE TABLE one (id int);")
    write(directory, "0002_second.sql", "CREATE TABLE two (id int);\nINSERT INTO two VALUES (1);")
    return directory


def rows(url: str, query: str) -> list[tuple[object, ...]]:
    with psycopg.connect(url) as conn:
        return conn.execute(query.encode()).fetchall()


def tables(url: str) -> set[str]:
    found = rows(url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {str(r[0]) for r in found}


def test_shipped_migrations_are_valid() -> None:
    migrations = discover(MIGRATIONS)
    assert migrations[0].label == "0001_base"


def test_upgrade_applies_in_order_and_records_each(empty_database_url: str, mdir: Path) -> None:
    assert upgrade(mdir, empty_database_url) == ["0001_first", "0002_second"]
    assert rows(empty_database_url, "SELECT version, name FROM schema_migrations ORDER BY 1") == [
        (1, "first"),
        (2, "second"),
    ]
    stored = rows(empty_database_url, "SELECT checksum, applied_at FROM schema_migrations")
    assert all(len(str(c)) == 64 and at is not None for c, at in stored)
    assert tables(empty_database_url) >= {"one", "two", "schema_migrations"}


def test_upgrade_twice_is_a_no_op(empty_database_url: str, mdir: Path) -> None:
    upgrade(mdir, empty_database_url)
    before = rows(empty_database_url, "SELECT * FROM schema_migrations ORDER BY 1")
    assert upgrade(mdir, empty_database_url) == []
    assert rows(empty_database_url, "SELECT * FROM schema_migrations ORDER BY 1") == before
    assert rows(empty_database_url, "SELECT count(*) FROM two") == [(1,)]


def test_new_file_is_applied_later(empty_database_url: str, mdir: Path) -> None:
    upgrade(mdir, empty_database_url)
    write(mdir, "0003_third.sql", "CREATE TABLE three (id int);")
    assert upgrade(mdir, empty_database_url) == ["0003_third"]


def test_changed_checksum_of_an_applied_file_applies_nothing(
    empty_database_url: str, mdir: Path
) -> None:
    upgrade(mdir, empty_database_url)
    write(mdir, "0001_first.sql", "CREATE TABLE one (id int, extra int);")
    write(mdir, "0003_third.sql", "CREATE TABLE three (id int);")
    with pytest.raises(MigrationError, match="0001_first was modified"):
        upgrade(mdir, empty_database_url)
    assert "three" not in tables(empty_database_url)
    assert rows(empty_database_url, "SELECT count(*) FROM schema_migrations") == [(2,)]


def test_a_gap_fails_without_applying_anything(empty_database_url: str, mdir: Path) -> None:
    write(mdir, "0004_fourth.sql", "CREATE TABLE four (id int);")
    with pytest.raises(MigrationError, match="gap"):
        upgrade(mdir, empty_database_url)
    assert "one" not in tables(empty_database_url)
    assert "schema_migrations" not in tables(empty_database_url)


def test_a_duplicate_number_fails_without_applying_anything(
    empty_database_url: str, mdir: Path
) -> None:
    write(mdir, "0002_other.sql", "CREATE TABLE other (id int);")
    with pytest.raises(MigrationError, match="duplicate migration number 0002"):
        upgrade(mdir, empty_database_url)
    assert "one" not in tables(empty_database_url)


@pytest.mark.parametrize(
    "name", ["1_short.sql", "0003_Upper.sql", "0003-dash.sql", "0000_zero.sql"]
)
def test_malformed_names_fail(empty_database_url: str, mdir: Path, name: str) -> None:
    write(mdir, name, "SELECT 1;")
    with pytest.raises(MigrationError):
        upgrade(mdir, empty_database_url)
    assert "one" not in tables(empty_database_url)


def test_non_sql_files_are_ignored(empty_database_url: str, mdir: Path) -> None:
    write(mdir, "README.md", "notes")
    assert upgrade(mdir, empty_database_url) == ["0001_first", "0002_second"]


def test_missing_directory_fails(empty_database_url: str, tmp_path: Path) -> None:
    with pytest.raises(MigrationError, match="not found"):
        upgrade(tmp_path / "nope", empty_database_url)


def test_an_applied_migration_without_a_file_fails(empty_database_url: str, mdir: Path) -> None:
    upgrade(mdir, empty_database_url)
    (mdir / "0002_second.sql").unlink()
    with pytest.raises(MigrationError, match="0002_second has no file"):
        upgrade(mdir, empty_database_url)


def test_a_renamed_applied_file_fails(empty_database_url: str, mdir: Path) -> None:
    upgrade(mdir, empty_database_url)
    (mdir / "0002_second.sql").rename(mdir / "0002_renamed.sql")
    with pytest.raises(MigrationError, match="renamed"):
        upgrade(mdir, empty_database_url)


def test_out_of_order_history_is_refused(empty_database_url: str, mdir: Path) -> None:
    write(mdir, "0003_third.sql", "CREATE TABLE three (id int);")
    upgrade(mdir, empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = 2")
        conn.execute("DROP TABLE two")
    with pytest.raises(MigrationError, match="older than the latest"):
        upgrade(mdir, empty_database_url)
    assert "two" not in tables(empty_database_url)


def test_a_failing_migration_rolls_back_itself_and_keeps_earlier_ones(
    empty_database_url: str, mdir: Path
) -> None:
    write(mdir, "0003_bad.sql", "CREATE TABLE three (id int);\nSELECT 1/0;")
    with pytest.raises(psycopg.errors.DivisionByZero):
        upgrade(mdir, empty_database_url)
    assert rows(empty_database_url, "SELECT version FROM schema_migrations ORDER BY 1") == [
        (1,),
        (2,),
    ]
    assert "three" not in tables(empty_database_url)
    # The lock was released: a corrected file applies.
    write(mdir, "0003_bad.sql", "CREATE TABLE three (id int);")
    assert upgrade(mdir, empty_database_url) == ["0003_bad"]


def test_a_migration_and_its_history_row_commit_together(
    empty_database_url: str, mdir: Path
) -> None:
    # The migration succeeds, then the runner's own history insert fails (the row exists): the
    # table the migration created must roll back with it.
    write(
        mdir,
        "0003_clash.sql",
        "CREATE TABLE three (id int);\n"
        "INSERT INTO schema_migrations (version, name, checksum) VALUES (3, 'clash', 'x');",
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        upgrade(mdir, empty_database_url)
    assert "three" not in tables(empty_database_url)
    assert rows(empty_database_url, "SELECT version FROM schema_migrations ORDER BY 1") == [
        (1,),
        (2,),
    ]


def test_concurrent_upgrades_apply_each_file_once(empty_database_url: str, tmp_path: Path) -> None:
    directory = tmp_path / "m"
    directory.mkdir()
    write(
        directory,
        "0001_counter.sql",
        "CREATE TABLE counter (n int);\nSELECT pg_sleep(1);\nINSERT INTO counter VALUES (1);",
    )
    write(directory, "0002_more.sql", "INSERT INTO counter VALUES (2);")
    barrier = threading.Barrier(3)

    def run() -> list[str]:
        barrier.wait()
        return upgrade(directory, empty_database_url)

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(run) for _ in range(3)]
        results = [f.result(timeout=60) for f in futures]
    applied = sorted(label for result in results for label in result)
    assert applied == ["0001_counter", "0002_more"]
    assert rows(empty_database_url, "SELECT n FROM counter ORDER BY 1") == [(1,), (2,)]
    assert rows(empty_database_url, "SELECT count(*) FROM schema_migrations") == [(2,)]


def test_the_runner_never_leaves_the_advisory_lock_held(
    empty_database_url: str, mdir: Path
) -> None:
    upgrade(mdir, empty_database_url)
    assert rows(
        empty_database_url, "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
    ) == [(0,)]


def test_connection_failure_is_generic(tmp_path: Path, mdir: Path) -> None:
    secret = "sentinel-migrate-password"
    url = f"postgresql://brain:{secret}@127.0.0.1:1/brain"
    with pytest.raises(MigrationError) as info:
        upgrade(mdir, url, connect_timeout=2)
    assert secret not in repr(info.value) + str(info.value)
    assert "127.0.0.1" not in str(info.value)


def _cli_env(settings_url: str, secrets: Path, **extra: str) -> dict[str, str]:
    parts = conninfo_to_dict(settings_url)
    (secrets / "database_password").write_text(str(parts["password"]))
    return {
        "PATH": "/usr/bin:/bin",
        "BRAIN_DATABASE_HOST": str(parts["host"]),
        "BRAIN_DATABASE_PORT": str(parts["port"]),
        "BRAIN_DATABASE_NAME": str(parts["dbname"]),
        "BRAIN_DATABASE_USER": str(parts["user"]),
        "BRAIN_SECRETS_DIR": str(secrets),
        **extra,
    }


def test_cli_upgrade_applies_then_reports_up_to_date(
    empty_database_url: str, mdir: Path, tmp_path: Path
) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    env = _cli_env(empty_database_url, secrets)
    command = [sys.executable, "-m", "brain.core.migrate", "upgrade", "--dir", str(mdir)]
    first = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines() == ["applied 0001_first", "applied 0002_second"]
    second = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert second.returncode == 0
    assert second.stdout.strip() == "up to date"
    password = str(conninfo_to_dict(empty_database_url)["password"])
    assert password not in first.stdout + first.stderr + second.stdout + second.stderr


def test_cli_failure_prints_no_secret_and_exits_non_zero(tmp_path: Path, mdir: Path) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "database_password").write_text("sentinel-cli-password")
    env = {
        "PATH": "/usr/bin:/bin",
        "BRAIN_DATABASE_PORT": "1",
        "BRAIN_SECRETS_DIR": str(secrets),
    }
    result = subprocess.run(
        [sys.executable, "-m", "brain.core.migrate", "upgrade", "--dir", str(mdir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "sentinel-cli-password" not in result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_cli_without_the_secret_names_the_file_only(tmp_path: Path, mdir: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "brain.core.migrate", "upgrade", "--dir", str(mdir)],
        env={"PATH": "/usr/bin:/bin", "BRAIN_SECRETS_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "database_password" in result.stderr


def test_main_is_importable_and_default_directory_is_migrations() -> None:
    assert migrate.main.__module__ == "brain.core.migrate"
    assert (REPO / "migrations" / "0001_base.sql").is_file()
