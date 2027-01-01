"""The table of rights (M12-36 decisions 2 and 3): its bounds, written out here a second time, and
its form. Pure."""

from __future__ import annotations

import pytest

from brain.operations.database_grants_policy import (
    DELETE,
    EVERY,
    FUNCTIONS,
    INSERT,
    NAMES,
    SELECT,
    SEQUENCES,
    TABLES,
    UPDATE,
    Right,
    Role,
    rights,
)

WRITES = {INSERT, UPDATE, DELETE}


def on(role: Role, table: str) -> set[str]:
    """The role's privileges on the table, of whatever columns."""
    return set(TABLES[table].get(role, {}))


def writes(role: Role) -> set[tuple[str, str]]:
    return {(table, each) for table in TABLES for each in on(role, table) & WRITES}


@pytest.mark.parametrize("role", [Role.API, Role.METRICS])
def test_two_roles_only_read_and_only_named_columns(role: Role) -> None:
    assert writes(role) == set()
    assert all(held[role][SELECT] != EVERY for held in TABLES.values() if role in held)
    assert not any(role in roles for roles in FUNCTIONS.values())


def test_the_bounds_of_the_api() -> None:
    assert TABLES["coverage_items"][Role.API] == {SELECT: ("asset_id", "state")}
    assert TABLES["extraction_parts"][Role.API] == {
        SELECT: ("extraction_id", "kind", "position", "format", "part_hash")
    }
    for table in (
        *("coverage_counts", "jobs", "job_costs", "sync_runs", "sync_checkpoints"),
        *("purge_record", "source_secret_bindings", "schema_migrations", "extraction_stalls"),
    ):
        assert on(Role.API, table) == set(), table
    assert not {"config", "name", "schedule"} & set(TABLES["sources"][Role.API][SELECT])


def test_the_bounds_of_the_metrics() -> None:
    assert {table for table, held in TABLES.items() if Role.METRICS in held} == {
        *("sources", "sync_runs", "jobs", "job_costs", "purge_record"),
        *("service_identities", "service_identity_principals", "service_identity_sources"),
    }
    assert not {"config", "name"} & set(TABLES["sources"][Role.METRICS][SELECT])


def test_the_bounds_of_the_console() -> None:
    assert writes(Role.CONSOLE) == {
        ("sources", INSERT),
        ("sources", UPDATE),
        *(("source_secret_bindings", each) for each in WRITES),
        ("jobs", INSERT),
        ("operator_requests", INSERT),  # what a client asks for, and what becomes of it (M13-29)
        ("operator_requests", UPDATE),
        ("collections", UPDATE),  # what a person confirms (M13-25)
        ("service_identities", INSERT),
        ("service_identities", UPDATE),
        # What a reading identity holds it adds and takes away, and never changes (M12-85).
        *(("service_identity_principals", each) for each in (INSERT, DELETE)),
        *(("service_identity_sources", each) for each in (INSERT, DELETE)),
    }
    assert TABLES["collections"][Role.CONSOLE][UPDATE] == ("retired_at",)
    assert TABLES["service_identities"][Role.CONSOLE][UPDATE] == ("enabled",)
    assert TABLES["service_identities"][Role.CONSOLE][INSERT] == ("name", "description", "enabled")
    changes = TABLES["operator_requests"][Role.CONSOLE]
    # As the worker, and besides it alone who decided and when (M13-18).
    carried_out = TABLES["operator_requests"][Role.WORKER][UPDATE]
    assert changes[UPDATE] == (*carried_out, "decided_by", "decided_at")


def test_the_bounds_of_the_worker() -> None:
    for table in (
        *("service_identity_principals", "service_identity_sources"),
        "purge_record",
    ):
        assert on(Role.WORKER, table) == set()
    assert on(Role.WORKER, "source_secret_bindings") == {SELECT}
    assert TABLES["sources"][Role.WORKER] == {SELECT: EVERY, UPDATE: ("updated_at",)}  # a lock
    # And the history (M12-106); never ``retired_at``.
    assert TABLES["collections"][Role.WORKER][UPDATE] == ("name", "history", "history_listed")


@pytest.mark.parametrize("role", [Role.WORKER, Role.PURGE])
def test_the_bounds_of_who_carries_requests_out(role: Role) -> None:
    # Whether the one who asked for something, or confirmed it, may still act (M13-21).
    assert TABLES["service_identities"][role] == {SELECT: ("name", "enabled")}
    # It says how a request goes on and never that somebody has confirmed it.
    changes = TABLES["operator_requests"][role]
    assert on(role, "operator_requests") == {SELECT, UPDATE}
    assert not {"decided_by", "decided_at", "*"} & set(changes[UPDATE])


def test_what_one_role_alone_may_write() -> None:
    def writing(table: str, *privileges: str) -> set[Role]:
        return {role for role in Role if on(role, table) & set(privileges)}

    assert writing("service_identities", INSERT, UPDATE) == {Role.OPERATOR, Role.CONSOLE}
    assert writing("service_identities", DELETE) == set()
    for table in ("service_identity_principals", "service_identity_sources"):
        for privilege in (INSERT, DELETE):  # M12-85: the commands and a confirmed request
            assert writing(table, privilege) == {Role.OPERATOR, Role.CONSOLE}
        assert writing(table, UPDATE) == set()
    assert writing("purge_record", *WRITES) == {Role.PURGE}
    assert writing("assets", DELETE) == {Role.PURGE}
    assert writing("source_secret_bindings", *WRITES) == {Role.CONSOLE, Role.OPERATOR}
    changes = [r for r in Role if "retired_at" in TABLES["collections"].get(r, {}).get(UPDATE, ())]
    assert changes == [Role.CONSOLE, Role.OPERATOR]


def test_the_purge_changes_only_the_mark_of_an_index_entry() -> None:
    assert TABLES["search_index_entries"][Role.PURGE] == {
        **{SELECT: EVERY, DELETE: EVERY},
        UPDATE: ("index_name",),
    }


def test_the_worker_alone_makes_a_manifest_of_the_code_index() -> None:
    """The purge asks for a removal and forgets the manifest, for an enabled source too (M08-31)."""
    for table in ("code_index_snapshots", "code_index_files"):
        for privilege in (INSERT, UPDATE):
            assert {role for role in Role if privilege in on(role, table)} <= {Role.WORKER}
    assert on(Role.PURGE, "code_index_snapshots") == {SELECT, DELETE}
    assert on(Role.PURGE, "code_index_files") == {SELECT, DELETE}  # a removed revision (M12-111)
    changes = TABLES["code_index_snapshots"][Role.WORKER][UPDATE]
    assert set(changes) == {"created_at", "unserved", "waited"}


def test_the_gap_report_reads_no_path_of_the_code_index() -> None:
    key = {"source_id", "repo_key", "snapshot"}
    for role in (Role.CONSOLE, Role.OPERATOR):
        (snapshots,), (files,) = (
            TABLES[table][role].items() for table in ("code_index_snapshots", "code_index_files")
        )
        assert (snapshots[0], set(snapshots[1])) == (
            SELECT,
            key | {"created_at", "unserved", "waited"},
        )
        assert (files[0], set(files[1])) == (SELECT, key | {"asset_id", "revision_id"})
    for table in ("code_index_snapshots", "code_index_files"):
        assert on(Role.METRICS, table) == set()


def test_the_form_of_the_table() -> None:
    for table, held in TABLES.items():
        for role, by_privilege in held.items():
            assert by_privilege, (table, role)
            assert set(by_privilege) <= {SELECT, *WRITES}
            assert by_privilege.get(DELETE, EVERY) == EVERY  # a row, not a column
            for columns in by_privilege.values():
                assert columns
                assert len(set(columns)) == len(columns), (table, role)
                assert columns == EVERY or not set(columns) & set(EVERY)


def test_every_right_of_a_role() -> None:
    assert all(Right("schema", "", None, "USAGE") in rights(role) for role in Role)
    assert {right.privilege for role in Role for right in rights(role)} == {
        *(SELECT, INSERT, UPDATE, DELETE),
        *("USAGE", "EXECUTE"),
    }
    assert set(SEQUENCES) == NAMES["sequence"]
    taken = {(role, right) for role in Role for right in rights(role) if right.kind == "sequence"}
    # Whoever writes documents to the index takes its version; UPDATE would let it set one back.
    version = Right("sequence", "search_index_writes_seq", None, "USAGE")
    assert taken == {(role, version) for role in (Role.WORKER, Role.OPERATOR, Role.PURGE)}
    assert str(Right("table", "sources", "id", SELECT)) == "SELECT (id) on table sources"
    assert str(Right("schema", "", None, "USAGE")) == "USAGE on schema"
