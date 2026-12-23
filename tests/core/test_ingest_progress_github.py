"""M12-17 criterion 2: a GitHub run stopped after a ``:0`` checkpoint goes on in the next run.

The real connector over its recorded fakes and a real mirror, real PostgreSQL, the real ``sync``
handler. Synthetic data only (the M05-6 organisation).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import README, alpha_file
from tests.connectors.github.org_engine_support import org_rig
from tests.connectors.github.org_fake import ALPHA
from tests.connectors.github.org_git import EDITED, FIRST

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ZERO_RESUME = re.compile(r"v3:git:[0-9]+:[0-9a-f]{40}:[0-9a-f]{40}:0")


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def test_zero_resume_goes_on(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with org_rig(engine_url, tmp_path, monkeypatch) as rig:
        rig.remotes.push(ALPHA, rig.remotes.alpha["first"])
        await rig.sync()
        rig.model.touch()
        rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
        stopped = asyncio.Event()

        async def hook(url: str) -> None:
            if ZERO_RESUME.fullmatch(await rig.checkpoint() or ""):
                stopped.set()
                await asyncio.Event().wait()

        rig.transport.hook = hook
        task = asyncio.create_task(rig.sync())
        await asyncio.wait_for(stopped.wait(), 60)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ZERO_RESUME.fullmatch(await rig.checkpoint() or "")
        assert alpha_file("moved.md") not in await rig.live()
        rig.transport.hook = None

        await asyncio.wait_for(rig.sync(), 60)
        assert (await rig.runs())[-1][1] == "succeeded"
        assert alpha_file("moved.md") in await rig.live()
        assert len(await rig.revisions(README)) == 2
        assert FIRST[b"README.md"] != EDITED[b"README.md"]
