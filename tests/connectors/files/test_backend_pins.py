"""Two branches of the walk and the sweep that no earlier test reached (``docs/work/M04-20.md``
criterion 11, from the PR #274 reviews), on both backends, and ``stat_path``'s re-check of the
local directories (criterion 6)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_backend, local_read, smb_backend
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    TooLarge,
    Vanished,
    open_backend,
)
from brain.core.connector_api import ItemRef, PermissionUnknown, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.smb_support import HostWriter

pytestmark = pytest.mark.anyio
Share = tuple[type[Any], Path, Source]


@pytest.fixture(params=["local", "smb"])
def share(request: pytest.FixtureRequest) -> Iterator[Share]:
    if request.param == "local":
        root: Path = request.getfixturevalue("open_root")
        extra: dict[str, object] = {"principal_host": smb_support.PRINCIPAL_HOST}
        yield local_backend.LocalBackend, root, support.source_with(root, extra)
        return
    for area in smb_support.area_fixture():
        yield smb_backend.SmbBackend, area.root, smb_support.smb_source(area.stand, area.name)


@pytest.mark.parametrize("error", [TooLarge, BackendFailure])
async def test_an_access_error_in_the_walk_is_unknown_evidence(
    share: Share, monkeypatch: pytest.MonkeyPatch, error: Callable[[], BackendError]
) -> None:
    """The file is reported with a new key, never left out as vanished."""
    backend, root, src = share
    if backend is local_backend.LocalBackend:  # an SMB share's evidence knows no user of this host
        support.needs_known_evidence()
    HostWriter(root).file("f", b"synthetic")
    (first,) = (await support.full_pass(src))[0]

    async def access(self: object, path: tuple[str, ...], file_id: int) -> Any:
        raise error()

    monkeypatch.setattr(backend, "access", access)
    (second,) = (await support.full_pass(src))[0]
    assert (second.kind, second.external_id) == ("changed", first.external_id)
    assert second.change_key != first.change_key
    with pytest.raises(PermissionUnknown):
        await FileShareConnector().permissions(src, ItemRef(first.external_id, "f"))


async def test_a_known_path_on_another_volume_is_deleted(
    share: Share, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``stat_path`` gives the item's id on another volume (a mount seam) and the walk does not
    list it there."""
    backend, root, src = share
    HostWriter(root).file("f", b"synthetic")
    HostWriter(root).file("stays", b"synthetic")
    first, _, _ = await support.full_pass(src)
    by_path = {str(change.path): change for change in first}
    listed, looked_up = backend.list_directory, backend.stat_path

    async def list_directory(self: object, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return tuple(e for e in await listed(self, path) if e.name != "f")

    async def stat_path(self: object, path: tuple[str, ...]) -> Entry:
        entry: Entry = await looked_up(self, path)
        return dataclasses.replace(entry, same_volume=path != ("f",))

    monkeypatch.setattr(backend, "list_directory", list_directory)
    monkeypatch.setattr(backend, "stat_path", stat_path)
    (change,) = (await support.full_pass(src))[0]
    assert (change.kind, change.external_id) == ("deleted", by_path["f"].external_id)


async def test_local_stat_path_checks_the_directories_again(
    open_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The directory is replaced by a link right after the last name was looked up in it."""
    support.write(open_root, "d/f")
    checked = local_read.recheck

    def replaced(*args: Any) -> None:
        (open_root / "d").rename(open_root / "aside")
        (open_root / "d").symlink_to(tmp_path)
        checked(*args)

    monkeypatch.setattr(local_read, "recheck", replaced)
    async with open_backend(support.source(open_root)) as backend:
        with pytest.raises(Vanished):
            await backend.stat_path(("d", "f"))
