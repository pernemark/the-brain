"""A file-share root outside the operator's local roots, through the real engine on PostgreSQL
(``docs/work/M04-10.md`` criterion 1).

``engine_rig`` runs ``brain.core.ingest`` and ``brain.core.reconcile`` with the real
``FileShareConnector``; the source's ``LocalRoots`` comes from the settings
(``BRAIN_LOCAL_ROOTS``) through ``engine_source``, as in production. Unset, a sync and a reconcile
fail with ``LocalRootRefused``, the run records the class, and no asset is added, changed or
deleted. Synthetic trees only; the principal host is under ``.test``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.config import Settings
from brain.core.connector_api import LocalRootRefused
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.support import write
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio
REFUSED_TEXT = "the local path is not under an allowed local root"


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def _state(rig: Rig) -> list[tuple[Any, ...]]:
    """Every asset of the rig's source with its deletion mark, path, revision and evidence."""
    return await rig.rows(
        "SELECT external_id, deleted_at IS NOT NULL, path, current_revision_id, "
        "current_evidence_id FROM assets WHERE source_id = %s ORDER BY external_id",
        rig.source_id,
    )


def _without_roots(rig: Rig) -> None:
    """The rig's engine from now on with ``BRAIN_LOCAL_ROOTS`` unset (no root allowed)."""
    settings = Settings.model_validate({"database_pool_max": 4})
    rig.env = dataclasses.replace(rig.env, settings=settings)
    rig.settings = settings


async def _both_refused(rig: Rig) -> None:
    for job in (rig.sync, rig.reconcile):
        with pytest.raises(LocalRootRefused) as raised:
            await job()
        assert str(raised.value) == REFUSED_TEXT


async def test_an_unlisted_root_never_syncs(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve() / "share"
    write(root, "a.txt", b"synthetic one")
    async with files_rig(engine_url, root, monkeypatch, allow=False) as rig:
        await _both_refused(rig)
        assert await _state(rig) == []
        assert await rig.runs() == [
            ("backfill", "failed", {"error_class": "LocalRootRefused"}),
            ("reconcile", "failed", {"error_class": "LocalRootRefused"}),
        ]


async def test_a_root_no_longer_listed_changes_nothing(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve() / "share"
    write(root, "a.txt", b"synthetic one")
    write(root, "b.txt", b"synthetic two")
    async with files_rig(engine_url, root, monkeypatch) as rig:
        await rig.sync()
        before = await _state(rig)
        assert {(row[1], row[2]) for row in before} == {(False, "a.txt"), (False, "b.txt")}
        checkpoint = await rig.checkpoint()
        # What a sync or reconcile that ran would change: new content, a deletion, a new file.
        write(root, "a.txt", b"synthetic one, changed")
        (root / "b.txt").unlink()
        write(root, "c.txt", b"synthetic three")
        _without_roots(rig)

        await _both_refused(rig)

        assert await _state(rig) == before
        assert await rig.checkpoint() == checkpoint
        assert [(r[0], r[1], r[2]) for r in (await rig.runs())[1:]] == [
            ("incremental", "failed", {"error_class": "LocalRootRefused"}),
            ("reconcile", "failed", {"error_class": "LocalRootRefused"}),
        ]
