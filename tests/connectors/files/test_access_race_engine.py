"""A narrowed file while another process writes in its directory, through the real engine on
PostgreSQL (``docs/work/M04-23.md`` criterion 2; D5, D13). Synthetic trees only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.access_race import Race, once, stir
from tests.connectors.files.engine_rig import HOST, files_rig
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.core.engine_support import Rig
from tests.permissions.support import scope, user

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def _stranger_sees(rig: Rig, ext: str) -> bool:
    """Whether an account that only ``other`` grants anything may see the item."""
    asset_id = (await rig.asset(ext))[0]
    subject = user("stranger", f"fs:uid/{HOST}/4242", f"fs:other/{HOST}")
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        decision = await evaluator.decide(
            conn,
            subject,
            scope(rig.source_id, principals=subject),
            asset_id,
            freshness=Freshness(30 * 86_400),
        )
    return decision.visible


async def test_a_narrowed_file_is_hidden_by_the_same_sync(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "d/f.txt")
        path.chmod(0o644)
        path.parent.chmod(0o755)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        assert await _stranger_sees(rig, ext)
        path.chmod(0o600)

        def sibling() -> None:
            write(open_root, "d/sibling.txt").chmod(0o600)
            stir(path.parent)

        race = Race(monkeypatch, path.parent, once(sibling))
        await rig.sync()
        assert race.reads >= 2
        assert not await _stranger_sees(rig, ext)
        assert (await rig.current_evidence(ext))[0] == "known"
