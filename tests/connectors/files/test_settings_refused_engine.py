"""Refused settings through the real engine on PostgreSQL (``docs/work/M12-124.md`` criterion 6).

A source that synced is given a setting that the connector refuses: a sync and a reconcile fail
with the connector's own class, as they did before it was a ``SettingsRefused``, and no asset is
added, changed or deleted. Synthetic trees only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.connectors.files.errors import ConfigError
from brain.core.catalog import sources
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.support import write
from tests.connectors.files.test_roots_engine import _state

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def test_refused_settings_change_nothing(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve() / "share"
    write(root, "a.txt", b"synthetic one")
    write(root, "b.txt", b"synthetic two")
    async with files_rig(engine_url, root, monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        before, runs = await _state(rig), await rig.runs()
        assert len(before) == 2
        [(config,)] = await rig.rows("SELECT config FROM sources WHERE id = %s", rig.source_id)
        async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as conn:
            await sources.upsert(
                conn,
                name="files-engine",
                connector_type="files",
                config={**config, "page_size": 0},
            )
        for job in (rig.sync, rig.reconcile):
            with pytest.raises(ConfigError) as raised:
                await job()
            assert raised.value.setting == "page_size"
        assert await _state(rig) == before
        failed = (await rig.runs())[len(runs) :]
        assert [(status, counts) for _, status, counts in failed] == [
            ("failed", {"error_class": "ConfigError"}),
            ("failed", {"error_class": "ConfigError"}),
        ]
