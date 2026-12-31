"""What each role is refused (M12-36 criterion 5), as a login user of it on the real server: the
bounds of decision 3 written out as statements, and every privilege on every column of every table
tried and compared with the policy. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql

from brain.operations.database_grants_policy import DELETE, EVERY, INSERT, SELECT, TABLES, Role
from brain.operations.database_grants_policy import UPDATE as CHANGE
from tests.operations.database_role_support import Conn, RoleSet, granted_database, role_set

IDENTITIES = ("service_identities", "service_identity_principals", "service_identity_sources")
UNREAD = (
    *("coverage_counts", "jobs", "job_costs", "sync_runs", "sync_checkpoints", "purge_record"),
    "source_secret_bindings",
)
WRITTEN = [table for table in TABLES if table != "coverage_counts"]  # that one is a view


def _writes(*tables: str, but: str = "") -> list[str]:
    """A write of each kind on each table, without the kinds that ``but`` names."""
    made = {
        "INSERT": "INSERT INTO {} DEFAULT VALUES",
        "UPDATE": "UPDATE {} SET {} = {} WHERE false",
        "DELETE": "DELETE FROM {} WHERE false",
        "TRUNCATE": "TRUNCATE {}",
    }
    column = {"service_identity_principals": "name", "service_identity_sources": "name"}
    found = []
    for table in tables:
        first = column.get(table, "")
        for kind, text in made.items():
            if kind not in but.split() and (kind != "UPDATE" or first):
                found.append(text.format(table, first, first))
    return found


CARRYING_OUT = [
    # Of an identity they read the name and whether it is enabled, and nothing else (M13-21).
    "SELECT * FROM service_identities",
    "SELECT i FROM service_identities i",
    "SELECT description FROM service_identities",
    "SELECT created_at FROM service_identities",
    "SELECT name FROM service_identities FOR SHARE",
    "UPDATE service_identities SET name = name",
    "UPDATE service_identities SET description = ''",
    "UPDATE service_identities SET enabled = true",
    "UPDATE service_identities SET created_at = now()",
    "SELECT 1 FROM service_identity_principals",
    "SELECT 1 FROM service_identity_sources",
    # Of a request they change how far it is, never what it says or who confirmed it.
    "INSERT INTO operator_requests DEFAULT VALUES",
    "DELETE FROM operator_requests",
    "TRUNCATE operator_requests",
    "UPDATE operator_requests SET decided_by = 'operator'",
    "UPDATE operator_requests SET decided_at = now()",
    "UPDATE operator_requests SET needs_person = false",
    "UPDATE operator_requests SET performer = 'worker'",
    "UPDATE operator_requests SET channel = 'console'",
    "UPDATE operator_requests SET source_id = NULL",
    "UPDATE operator_requests SET settings_digest = NULL",
    "UPDATE operator_requests SET asked_by = 'operator'",
    "UPDATE operator_requests SET steps = '[]'",
    "UPDATE operator_requests SET expires_at = now()",
]
"""What is refused to the two roles that carry requests out (M13-21, M13-22)."""

BOUNDS: dict[Role, list[str]] = {
    Role.API: [
        *_writes(*WRITTEN),
        *(f"SELECT 1 FROM {table}" for table in UNREAD),
        # The history of the last whole listing is the worker's (M12-106).
        "SELECT history_listed FROM collections",
        "SELECT config FROM sources",
        "SELECT * FROM sources",
        "SELECT name FROM sources",
        "SELECT reason FROM coverage_items",
        "SELECT * FROM coverage_items",
        "SELECT reason FROM asset_revisions",
        "SELECT media_type FROM content_objects",
        "SELECT asset_id FROM revision_extractions",
        "SELECT content_hash FROM extractions",
        "SELECT size FROM content_objects FOR SHARE",
        "UPDATE content_objects SET size = 0 WHERE false",
    ],
    Role.METRICS: [
        *_writes(*WRITTEN),
        "SELECT title FROM assets",
        "SELECT path FROM assets",
        "SELECT 1 FROM content_objects",
        "SELECT config FROM sources",
        "SELECT name FROM sources",
        "SELECT 1 FROM source_secret_bindings",
        "SELECT last_error FROM jobs",
    ],
    Role.CONSOLE: [
        *_writes("assets", "permission_evidence", "purge_record", "sync_runs"),
        # The principals and sources of an identity it adds and takes away (M12-85), never changes.
        *_writes(*IDENTITIES[1:], but="INSERT DELETE"),
        # It adds, blocks and allows an identity, for a confirmed request (M13-25), no more.
        *_writes("service_identities", but="INSERT"),
        "UPDATE service_identities SET name = name",
        "UPDATE service_identities SET description = ''",
        "UPDATE service_identities SET created_at = now()",
        "DELETE FROM sources",
        "DELETE FROM jobs",
        "UPDATE jobs SET state = 'queued'",
        "SELECT title FROM assets",
        "SELECT 1 FROM content_objects",
        "SELECT content_hash FROM asset_revisions",
        "UPDATE collections SET name = ''",  # of a collection `retired_at` alone (M13-25)
        "UPDATE collections SET external_id = external_id",
        "DELETE FROM collections",
        "INSERT INTO collections DEFAULT VALUES",
        "SELECT result_hash FROM extractions",
        "SELECT selection FROM extraction_stalls",
        # Which files are in the code index, and never their names (M08-31).
        "SELECT path FROM code_index_files",
        "SELECT * FROM code_index_files",
        "UPDATE code_index_snapshots SET unserved = 0",
        "DELETE FROM code_index_snapshots",
    ],
    Role.WORKER: [
        *_writes(*IDENTITIES, "source_secret_bindings", "purge_record"),
        "INSERT INTO sources DEFAULT VALUES",
        "DELETE FROM sources",
        "UPDATE sources SET enabled = true",
        "UPDATE sources SET config = '{}'",
        "UPDATE sources SET removed_at = NULL",
        "UPDATE source_secret_bindings SET secret_names = '{}'",
        "UPDATE collections SET retired_at = NULL",
        "DELETE FROM assets",
        "DELETE FROM permission_evidence",
        *CARRYING_OUT,
    ],
    Role.OPERATOR: [
        *_writes("assets", "permission_evidence", "content_objects", "purge_record", "sync_runs"),
        "UPDATE collections SET name = 'x'",
        "UPDATE service_identities SET name = 'x'",
        "DELETE FROM sources",
        "DELETE FROM service_identities",
        # The principals and sources of an identity it adds and takes away (M12-85), never changes.
        *_writes(*IDENTITIES[1:], but="INSERT DELETE"),
        # It takes a restored request out of the queue (M13-21), and ends those that would undo what
        # it switches off (M13-38). It does not see how one ended.
        "INSERT INTO operator_requests DEFAULT VALUES",
        "DELETE FROM operator_requests",
        "SELECT result FROM operator_requests",
        "SELECT failed_code FROM operator_requests",
        "SELECT settings_digest FROM operator_requests",
        "UPDATE operator_requests SET finished_at = now()",
        "UPDATE operator_requests SET result = '{}'",
        "UPDATE operator_requests SET failed_code = 'error'",
        "UPDATE operator_requests SET decided_by = 'operator'",
        "UPDATE operator_requests SET decided_at = now()",
        "UPDATE operator_requests SET steps = '[]'",
        # Which files are in the code index, and never their names (M08-31).
        "SELECT path FROM code_index_files",
        "SELECT * FROM code_index_files",
        "UPDATE code_index_snapshots SET unserved = 0",
        "DELETE FROM code_index_snapshots",
    ],
    Role.PURGE: [
        *_writes(*IDENTITIES, "source_secret_bindings", "jobs", "sync_runs"),
        "INSERT INTO assets DEFAULT VALUES",
        "INSERT INTO permission_evidence DEFAULT VALUES",
        "UPDATE sources SET removed_at = now()",
        "UPDATE sources SET enabled = true",
        "SELECT 1 FROM sources FOR KEY SHARE",
        "UPDATE collections SET retired_at = NULL",
        "UPDATE assets SET source_id = source_id",
        "DELETE FROM sources",
        "SELECT 1 FROM source_secret_bindings",
        # It forgets a manifest of the code index and makes none (M08-31).
        "INSERT INTO code_index_snapshots DEFAULT VALUES",
        "UPDATE code_index_snapshots SET created_at = now()",
        "UPDATE code_index_snapshots SET unserved = 0",
        "INSERT INTO code_index_files DEFAULT VALUES",
        *CARRYING_OUT,
    ],
}


@pytest.fixture(scope="module")
def place() -> Iterator[tuple[RoleSet, str]]:
    with role_set() as roles, granted_database(roles) as url:
        yield roles, url


def _allowed(conn: Conn, statement: sql.Composed | str) -> bool:
    """Whether the server's permission check lets the statement pass; nothing is kept."""
    with conn.transaction(force_rollback=True):
        try:
            conn.execute(statement.encode() if isinstance(statement, str) else statement)
        except psycopg.errors.InsufficientPrivilege:
            return False
        except psycopg.errors.IntegrityError:  # allowed, and the row is not one
            return True
    return True


@pytest.mark.parametrize("role", Role)
def test_the_bounds(place: tuple[RoleSet, str], role: Role) -> None:
    roles, url = place
    with psycopg.connect(roles.url(url, role), autocommit=True) as conn:
        assert [each for each in BOUNDS[role] if _allowed(conn, each)] == []


@pytest.mark.parametrize("role", Role)
def test_every_privilege_on_every_column(place: tuple[RoleSet, str], role: Role) -> None:
    """The server's own answer to each statement, against the table of rights."""
    roles, url = place
    with psycopg.connect(url) as admin:
        rows = admin.execute(
            "SELECT c.relname, a.attname, c.relkind = 'v', a.attidentity <> '' FROM pg_class c "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v')"
        ).fetchall()
    assert {row[0] for row in rows} == set(TABLES)
    wrong = []
    with psycopg.connect(roles.url(url, role), autocommit=True) as conn:
        for table, column, view, identity in rows:
            tried = {SELECT: "SELECT {column} FROM {table} WHERE false"}
            if not view and not identity:
                tried[INSERT] = "INSERT INTO {table} ({column}) SELECT NULL WHERE false"
                tried[CHANGE] = "UPDATE {table} SET {column} = DEFAULT"
                tried[DELETE] = "DELETE FROM {table}"
            held = TABLES[table].get(role, {})
            for privilege, text in tried.items():
                expected = held.get(privilege, ())
                statement = sql.SQL(text).format(
                    table=sql.Identifier(table), column=sql.Identifier(column)
                )
                if _allowed(conn, statement) != (expected == EVERY or column in expected):
                    wrong.append((privilege, table, column))
    assert wrong == []
