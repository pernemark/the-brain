"""An older text of a file is read only by those who could read it (M10-17 criterion 1), and its
link leads to where the file is now (M10-18 criteria 1 and 2): through the real sync and reconcile,
over HTTP and MCP. Synthetic trees only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.api.older_link_support import keep_link, kept_link, told_of_now
from tests.connectors.files.engine_rig import HOST, files_rig
from tests.connectors.files.support import (
    BASE_URL,
    file_id,
    needs_known_evidence,
    umask_zero,
    write,
)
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


async def test_the_link_after_a_move_out_of_a_closed_folder(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M10-18: the reader who was let in by the move gets the older text, and not the name of the
    folder that was closed to him."""
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "vault/cellar.txt", f"The cellar keeps the {WAS}.\n".encode())
        path.chmod(0o644)
        path.parent.chmod(0o700)
        hall = open_root / "hall"
        hall.mkdir()
        hall.chmod(0o755)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        await extract(rig)
        owner = (await rig.current_evidence(ext))[1]
        assert owner
        assert OTHER not in owner
        older = (await rig.current_revision(ext))[0]
        former = await kept_link(rig, ext, older)
        moved = path.rename(hall / "cellar.txt")
        await rig.sync()
        await rig.reconcile()
        assert await rig.current_revision(ext) == (older, "fetched")
        assert OTHER in (await rig.current_evidence(ext))[1]
        moved.write_text(f"The cellar keeps the {NOW}.\n")
        await rig.sync()
        await rig.reconcile()
        await keep_link(rig, ext, older, former)
        async with readers(rig, owner, [OTHER]) as seen:
            await told_of_now(
                seen,
                ext,
                older,
                text=WAS,
                link=f"{BASE_URL}hall/cellar.txt",
                former=["vault"],
            )
