"""Fixtures of the Confluence Cloud engine tests: a database of the test's own and the rig."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database

from .engine_support import SiteRig, site_rig


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SiteRig]:
    async with site_rig(engine_url, tmp_path, monkeypatch) as made:
        yield made
