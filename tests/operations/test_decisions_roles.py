"""``python -m brain.operations.decisions`` as the role ``brain_operator`` (``docs/work/M12-84.md``
decision 5, criterion 4). Real PostgreSQL, synthetic data."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege

from brain.core import service_identities as si
from brain.core.catalog import sources
from brain.operations import database_roles
from brain.operations.database_grants_policy import Role
from brain.operations.decisions_origin_calc import SHOWS_NOTHING
from tests.core.operator_request_support import put
from tests.operations.database_role_support import RoleSet, execute, granted_database, role_set
from tests.operations.decisions_support import run, saved, told
from tests.operations.onboard_support import Desk, clear_settings

pytestmark = pytest.mark.anyio
PRINCIPAL = "web:group/a"


@pytest.fixture
def granted() -> Iterator[tuple[RoleSet, str]]:
    """A migrated database after ``apply``, and the roles."""
    with role_set() as roles, granted_database(roles) as url:
        yield roles, url


@pytest.fixture
async def operator(
    granted: tuple[RoleSet, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Desk:
    """The command as a login user of ``brain_operator``, on a database that holds one of each."""
    roles, url = granted
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        made = await sources.upsert(conn, name="wiki", connector_type="web")
        await sources.upsert_collection(conn, made.id, "space")
        await si.add(conn, "reader")
        await si.set_principals(conn, "reader", [PRINCIPAL])
        await si.set_sources(conn, "reader", [made.id])
        await put(conn, "queued", performer="runner", steps=[{"action": "purge"}])
    clear_settings(monkeypatch)
    return Desk(roles.url(url, Role.OPERATOR), tmp_path, monkeypatch, capsys)


async def test_all_three_work_as_the_role(operator: Desk, granted: tuple[RoleSet, str]) -> None:
    file = await saved(operator)
    assert PRINCIPAL in file.read_text()
    same = await run(operator, "compare", str(file))
    assert (same.code, told(same), same.err) == (0, (SHOWS_NOTHING, []), "")
    off = await run(operator, "sources-off")
    assert (off.code, off.out) == (0, "switched_off: wiki\nrequests_taken_out: 1\n")
    assert (await run(operator, "compare", str(file))).code == 4
    roles, url = granted
    assert database_roles.execute("check", roles.prefix, conninfo=url) == []


@pytest.mark.parametrize(
    ("table", "column"),
    [("service_identity_principals", "principal"), ("service_identity_sources", "source_id")],
)
async def test_each_of_the_two_new_rights_is_needed(
    operator: Desk, granted: tuple[RoleSet, str], table: str, column: str
) -> None:
    roles, url = granted
    with psycopg.connect(url, autocommit=True) as owner:
        execute(owner, "REVOKE SELECT ({}) ON {} FROM {}", column, table, roles.role("operator"))
    found = await run(operator, "save")
    assert (found.code, found.out) == (1, "")
    assert "InsufficientPrivilege" in found.err


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO service_identity_principals VALUES ('reader', 'web:group/b')",
        "INSERT INTO service_identity_sources SELECT 'reader', id FROM sources",
        "UPDATE service_identity_principals SET principal = 'web:group/b'",
        "UPDATE service_identity_sources SET name = 'reader'",
        "DELETE FROM service_identity_principals",
        "DELETE FROM service_identity_sources",
        "UPDATE service_identities SET name = 'other'",
        "DELETE FROM service_identities",
        "SELECT result FROM operator_requests",  # it reads `steps`, to end a request (M13-38)
    ],
)
async def test_the_role_writes_no_more_than_before(operator: Desk, statement: str) -> None:
    with pytest.raises(InsufficientPrivilege):
        await operator.rows(statement)
