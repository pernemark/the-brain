"""What a deployment gives in ``PGOPTIONS`` (``docs/work/M12-91.md`` decision 6). A value that is
not UTF-8 is refused with a fixed text before the driver sees it: the driver's own error holds the
whole connection string in its ``repr``, the password included. Real PostgreSQL; the password and
the word in the options are made up.

Mutations, each red: ``_server_options`` without its look at the value; its error raised with the
cause or in the context of the failed encoding.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.config import Settings
from brain.core import db
from brain.core.health import default_checks, run_checks
from tests.core.test_db_dead_connection import settings_of

pytestmark = pytest.mark.anyio

PASSWORD = "synthetic-password-marker"
WORD = "synthetic-options-marker"
BROKEN = f"-c search_path={WORD}\udcff"
"""As Python shows it: the last byte of the variable is 0xff."""
FIXED = "PGOPTIONS is not valid UTF-8"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Nothing listens there: a test that got as far as the network would say something else."""
    (tmp_path / "database_password").write_text(PASSWORD)
    return Settings(secrets_dir=tmp_path, database_host="127.0.0.1", database_port=9)


def chain(error: BaseException | None) -> Iterator[BaseException]:
    """The error, its cause and its context, and theirs."""
    if error is not None:
        yield error
        yield from chain(error.__cause__)
        yield from chain(error.__context__)


def says_nothing(*texts: str) -> None:
    for text in texts:
        assert PASSWORD not in text
        assert WORD not in text


async def test_the_readiness_check_gives_its_one_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PGOPTIONS", BROKEN)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(db.DatabaseUnavailable) as raised:
        await db.ping(settings)
    assert str(raised.value) == FIXED
    says_nothing(*(repr(error) for error in chain(raised.value)))
    checks = {"database": default_checks(settings)["database"]}
    assert await run_checks(checks) == {"database": False}
    says_nothing(caplog.text, *(repr(vars(record)) for record in caplog.records))


def test_no_pool_begins_with_it(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGOPTIONS", BROKEN)
    with pytest.raises(db.DatabaseUnavailable) as raised:
        db.Database(settings)
    assert str(raised.value) == FIXED
    says_nothing(*(repr(error) for error in chain(raised.value)))


async def test_a_process_ends_with_the_fixed_text(settings: Settings) -> None:
    """The migration command, which has no text of its own for it."""
    own = {k: v for k, v in os.environ.items() if not k.startswith(("BRAIN_", "PG"))}
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "brain.core.migrate",
        "upgrade",
        env={
            **own,
            "BRAIN_SECRETS_DIR": str(settings.secrets_dir),
            "BRAIN_DATABASE_HOST": settings.database_host,
            "BRAIN_DATABASE_PORT": str(settings.database_port),
            "PGOPTIONS": BROKEN,
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(process.communicate(), 60)
    said = err.decode()
    assert (process.returncode, out) == (1, b"")
    assert said.splitlines()[-1].endswith(f"DatabaseUnavailable: {FIXED}")
    says_nothing(said)


async def test_a_valid_value_that_is_not_ascii_reaches_the_server(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGOPTIONS", "-c brain.word=pr\u00fcfung")
    used = db.Database(settings_of(migrated_database_url, tmp_path))
    await used.open()
    try:
        async with used.connection() as conn:
            cursor = await conn.execute("SELECT current_setting('brain.word')")
            assert await cursor.fetchone() == ("pr\u00fcfung",)
    finally:
        await used.close()
