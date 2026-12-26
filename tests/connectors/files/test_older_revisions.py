"""An older text of a file is read only by those who could read it (M10-17 criterion 1), through
the real sync and reconcile, over HTTP and MCP. Synthetic trees only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import HOST, files_rig
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.mcp.older_support import extract, readers

pytestmark = pytest.mark.anyio

OTHER = f"fs:other/{HOST}"
WAS, NOW = "medlar", "quince"


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def test_a_file_that_was_cleaned_and_opened(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "d/cellar.txt", f"The cellar keeps the {WAS}.\n".encode())
        path.chmod(0o600)
        path.parent.chmod(0o755)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        await extract(rig)
        status, owner = await rig.current_evidence(ext)
        assert status == "known"
        assert owner
        assert OTHER not in owner
        older = (await rig.current_revision(ext))[0]
        path.write_text(f"The cellar keeps the {NOW}.\n")
        await rig.sync()
        path.chmod(0o644)
        await rig.sync()
        await rig.reconcile()
        async with readers(rig, owner, [OTHER]) as seen:
            await seen.only_for_before(ext, older, WAS, NOW)
