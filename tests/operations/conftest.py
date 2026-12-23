from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.operations.console_write_support import Bench, make_bench
from tests.operations.onboard_support import Desk, clear_settings
from tests.worker.support import restored_logging


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """A command that a test calls in the process sets the root logger's level and handlers; they
    are put back, or they would change what a later test of any package logs."""
    with restored_logging():
        yield


@pytest.fixture
def db_url() -> Iterator[str]:
    """A fresh migrated database of the test's own, so the test knows every row in it."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def aconn(db_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """An autocommit connection to the test's own database, for setting up rows."""
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        yield conn


@pytest.fixture
def desk(
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Desk:
    """The onboarding command on a database, settings and a connector type of the test's own."""
    clear_settings(monkeypatch)
    return Desk(db_url, tmp_path, monkeypatch, capsys)


@pytest.fixture
async def bench(db_url: str, aconn: psycopg.AsyncConnection[Any], tmp_path: Path) -> Bench:
    """The console with its writes, on a database and directories of the test's own."""
    return await make_bench(db_url, aconn, tmp_path)
