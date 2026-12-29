"""A file that is moved out of a closed folder and not fetched, over the SMB stand-in
(``docs/work/M12-100.md`` amendment, point 7). Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.connectors.files.connector import FileShareConnector
from tests.connectors.files.moved_scene import FAILURES, moved_and_not_fetched
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, principal
from tests.connectors.files.test_smb_group_engine import _smb_rig, area, engine_url

__all__ = ["area", "engine_url"]

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("why", FAILURES)
@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_moved_out_of_a_closed_folder_and_not_fetched(
    engine_url: str,
    area: NtArea,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler: str,
    why: str,
) -> None:
    area.directory("closed", GROUP)
    area.directory("shared", GROUP, EVERYONE)
    area.file("closed/f.txt", GROUP, EVERYONE, data=b"synthetic text")
    ext = area.external_id("closed/f.txt")
    async with _smb_rig(engine_url, area, tmp_path, monkeypatch) as rig:
        await moved_and_not_fetched(
            rig,
            FileShareConnector,
            monkeypatch,
            ext=ext,
            move=lambda: (area.root / "closed/f.txt").rename(area.root / "shared/g.txt"),
            former=(principal(GROUP),),
            new=(principal(EVERYONE),),
            handler=handler,
            why=why,
        )
