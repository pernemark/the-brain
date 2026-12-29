from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.relationships import traversal
from tests.relationships.support import AConn, new_source


@pytest.fixture
async def aconn(migrated_database_url: str) -> AsyncIterator[AConn]:
    """An autocommit connection: each store call is its own transaction."""
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


@pytest.fixture
async def source_id(aconn: AConn) -> UUID:
    return await new_source(aconn)


# ---- the set read, on and off (``docs/work/M10-21.md`` criterion 6) ----------------------------


def _both_ways(module: str) -> bool:
    return ".leak." in module or module.endswith((".test_traversal", ".test_traversal_permissions"))


async def _nothing_left_out(
    conn: AConn, subject: object, scope: object, assets: bytes, **kw: Any
) -> frozenset[UUID]:
    """In place of ``hidden_assets.not_hidden``: every asset goes on to ``verify_hits``."""
    return frozenset(UUID(bytes=assets[at : at + 16]) for at in range(0, len(assets), 16))


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """The walk's suites run with the set read and without it, so that they still prove that
    ``verify_hits`` and ``graph_calc`` alone let nothing through. A test without a database runs
    once, and one that names ``set_read_on`` or ``set_read_off`` runs that way only."""
    names = metafunc.fixturenames
    if (
        not _both_ways(metafunc.module.__name__)
        or "migrated_database_url" not in names
        or {"set_read_on", "set_read_off"} & set(names)
    ):
        return
    names.append("set_read")
    metafunc.parametrize("set_read", ["set-read", "no-set-read"], indirect=True)


@pytest.fixture
def set_read(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.param == "no-set-read":
        monkeypatch.setattr(traversal, "not_hidden", _nothing_left_out)


@pytest.fixture
def set_read_on() -> None:
    """The test is about the set read: it runs with it only."""


@pytest.fixture
def set_read_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test counts what reaches ``verify_hits`` or the row read without the set read."""
    monkeypatch.setattr(traversal, "not_hidden", _nothing_left_out)
