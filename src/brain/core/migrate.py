"""Forward-only SQL migrations: ``python -m brain.core.migrate upgrade``.

Files are ``migrations/NNNN_<slug>.sql``, numbered from 0001 without gaps or duplicates. Each
pending file runs in its own transaction together with its row in ``schema_migrations``, under a
PostgreSQL advisory lock, so concurrent runs apply each file once. Everything is validated before
anything is applied: a changed applied file, a missing applied file, a gap or a duplicate number
makes ``upgrade`` fail with nothing applied. There are no downgrades; a fix is a new migration.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg

from brain.config import MissingSecret, Settings
from brain.core.db import connection_kwargs

# A fixed key for ``pg_advisory_lock`` ("brain" + "migr" as 64 bits).
LOCK_KEY = 0x627261696E6D6967
LOCK_TIMEOUT = "120s"
_FILE_RE = re.compile(r"(\d{4})_([a-z0-9]+(?:_[a-z0-9]+)*)\.sql")

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version integer PRIMARY KEY CHECK (version > 0),
    name text NOT NULL,
    checksum text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationError(Exception):
    """A migration cannot be applied. The message names files and versions only."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    checksum: str
    sql: str

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


def discover(directory: Path) -> list[Migration]:
    """Read and validate the migration files: well-formed names, no duplicates, no gaps."""
    if not directory.is_dir():
        raise MigrationError(f"migrations directory not found: {directory}")
    found: dict[int, Migration] = {}
    for path in sorted(directory.iterdir()):
        if path.suffix != ".sql" or not path.is_file():
            continue
        match = _FILE_RE.fullmatch(path.name)
        if match is None:
            raise MigrationError(f"malformed migration file name: {path.name}")
        version = int(match.group(1))
        if version == 0:
            raise MigrationError(f"migration numbers start at 0001: {path.name}")
        if version in found:
            raise MigrationError(
                f"duplicate migration number {version:04d}: {found[version].label}.sql "
                f"and {path.name}"
            )
        raw = path.read_bytes()
        try:
            sql = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise MigrationError(f"migration is not UTF-8: {path.name}") from None
        found[version] = Migration(version, match.group(2), hashlib.sha256(raw).hexdigest(), sql)
    migrations = [found[v] for v in sorted(found)]
    for expected, migration in enumerate(migrations, start=1):
        if migration.version != expected:
            raise MigrationError(f"gap in migration numbers: expected {expected:04d}")
    return migrations


def _pending(
    migrations: Sequence[Migration], applied: dict[int, tuple[str, str]]
) -> list[Migration]:
    """Check the applied history against the files and return the files still to apply."""
    local = {m.version: m for m in migrations}
    for version in sorted(applied):
        name, checksum = applied[version]
        if version not in local:
            raise MigrationError(f"applied migration {version:04d}_{name} has no file")
        if local[version].name != name:
            raise MigrationError(f"applied migration {version:04d} was renamed: {name}")
        if local[version].checksum != checksum:
            raise MigrationError(f"applied migration {local[version].label} was modified")
    pending = [m for m in migrations if m.version not in applied]
    if applied and pending and min(m.version for m in pending) < max(applied):
        raise MigrationError("a migration older than the latest applied one is not applied")
    return pending


def upgrade(directory: Path, conninfo: str = "", **connect_kwargs: Any) -> list[str]:
    """Apply every pending migration; return the labels applied (empty when up to date).

    ``conninfo`` and ``connect_kwargs`` are passed to ``psycopg.connect``. A migration file must
    not contain its own ``BEGIN`` or ``COMMIT``: the runner wraps it in a transaction.
    """
    migrations = discover(directory)
    try:
        conn = psycopg.connect(conninfo, autocommit=True, **connect_kwargs)
    except psycopg.Error:
        raise MigrationError("could not connect to the database") from None
    with conn:
        conn.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        try:
            conn.execute(_CREATE_TABLE)
            rows = conn.execute("SELECT version, name, checksum FROM schema_migrations").fetchall()
            applied = {int(v): (str(n), str(c)) for v, n, c in rows}
            done: list[str] = []
            for migration in _pending(migrations, applied):
                with conn.transaction():
                    # Bytes: the file is data, not a literal string, and has several statements.
                    conn.execute(migration.sql.encode())
                    conn.execute(
                        "INSERT INTO schema_migrations (version, name, checksum) "
                        "VALUES (%s, %s, %s)",
                        (migration.version, migration.name, migration.checksum),
                    )
                done.append(migration.label)
            return done
        finally:
            with suppress(psycopg.Error):  # closing the connection releases the lock anyway
                conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(prog="python -m brain.core.migrate")
    sub = made.add_subparsers(dest="command", required=True)
    up = sub.add_parser("upgrade", help="apply pending migrations")
    up.add_argument("--dir", type=Path, default=None, help="migrations directory")
    return made


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        settings = Settings()
        applied = upgrade(args.dir or settings.migrations_dir, **connection_kwargs(settings))
    except (MigrationError, MissingSecret) as exc:
        print(f"migrate: {exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # The error type only: driver text could echo SQL or connection details.
        print(f"migrate: database error ({type(exc).__name__})", file=sys.stderr)
        return 1
    for label in applied:
        print(f"applied {label}")
    if not applied:
        print("up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
