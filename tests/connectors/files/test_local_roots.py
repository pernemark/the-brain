"""The operator's local roots in the local backend (``docs/work/M04-10.md`` criterion 1, decisions
1 and 2; connector items, rule 20).

``backend.open_backend`` checks the configured root with ``source.local_roots.check`` before any
I/O on it: a root outside the list raises the core's ``LocalRootRefused`` unchanged from
``discover``, ``changes`` and ``fetch``, and ``permissions`` raises ``PermissionUnknown``. The
recorder of M04-6 sees no ``os`` call, ``parent_canonical`` is never called and
``os.path.realpath`` is never reached. Synthetic trees only; the principal host is under ``.test``.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_backend
from brain.core.connector_api import (
    ConnectorError,
    ItemRef,
    LocalRootRefused,
    LocalRoots,
    PermissionUnknown,
    Source,
    no_local_roots,
)
from brain.testing.local_roots import local_roots_for
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, write

pytestmark = pytest.mark.anyio
HOST = "roots.test"
REFUSED_TEXT = "the local path is not under an allowed local root"
UNKNOWN_TEXT = "the file share connector reports no permission evidence"
CANARY = b"LEAK-CANARY-ROOTS-CONTENT"


class NoIo:
    """Every way the local backend reaches the root before it opens it, recorded: the M04-6
    recorder (``os`` of the backend modules), ``local_backend.parent_canonical`` and
    ``os.path.realpath``."""

    def __init__(self, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch) -> None:
        self.recorder = recorder
        self.reached: list[str] = []
        canonical = local_backend.parent_canonical
        realpath = os.path.realpath

        def parent_canonical(root: str) -> bool:
            self.reached.append("parent_canonical")
            return canonical(root)

        def spy_realpath(path: Any, *args: Any, **kwargs: Any) -> Any:
            self.reached.append("realpath")
            return realpath(path, *args, **kwargs)

        monkeypatch.setattr(local_backend, "parent_canonical", parent_canonical)
        monkeypatch.setattr(os.path, "realpath", spy_realpath)

    def start(self) -> None:
        """Forget what the test itself did before the calls under test."""
        self.reached.clear()
        self.recorder.calls.clear()

    def assert_none(self) -> None:
        assert self.reached == []
        assert self.recorder.calls == []
        assert self.recorder.violations == []


@pytest.fixture
def no_io(recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch) -> NoIo:
    return NoIo(recorder, monkeypatch)


def _src(root: Path | str, roots: LocalRoots) -> Source:
    return support.source_with(root, {"principal_host": HOST}, roots=roots)


def _calls(src: Source) -> dict[str, Callable[[], Awaitable[object]]]:
    connector = FileShareConnector()
    ref = ItemRef("fid:1", "a.txt")
    return {
        "discover": lambda: connector.discover(src),
        "changes": lambda: connector.changes(src, None),
        "fetch": lambda: connector.fetch(src, ref),
    }


async def _refused(src: Source, no_io: NoIo) -> None:
    no_io.start()
    for name, call in _calls(src).items():
        with pytest.raises(ConnectorError) as raised:
            await call()
        assert type(raised.value) is LocalRootRefused, name  # never wrapped or remapped
        assert str(raised.value) == REFUSED_TEXT
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None
    for connector in (FileShareConnector(), support.checked_connector()):
        with pytest.raises(PermissionUnknown) as unknown:
            await connector.permissions(src, ItemRef("fid:1", "a.txt"))
        assert str(unknown.value) == UNKNOWN_TEXT
    # the refused class passes the core's own wrapper unchanged as well
    with pytest.raises(LocalRootRefused):
        await support.checked_connector().discover(src)
    no_io.assert_none()


def _share(base: Path, name: str = "share") -> Path:
    root = base.resolve() / name
    write(root, "a.txt", CANARY)
    return root


# --- refused roots: no I/O ---------------------------------------------------------------


async def test_the_default_allows_no_root(tmp_path: Path, no_io: NoIo) -> None:
    await _refused(_src(_share(tmp_path), no_local_roots()), no_io)


async def test_a_sibling_with_a_shared_prefix_is_refused(tmp_path: Path, no_io: NoIo) -> None:
    allowed = _share(tmp_path, "share")
    sibling = _share(tmp_path, "shared")
    await _refused(_src(sibling, local_roots_for(allowed)), no_io)


async def test_the_parent_of_an_allowed_root_is_refused(tmp_path: Path, no_io: NoIo) -> None:
    allowed = _share(tmp_path, "share")
    await _refused(_src(allowed.parent, local_roots_for(allowed)), no_io)


async def test_a_list_naming_another_directory_refuses(tmp_path: Path, no_io: NoIo) -> None:
    root = _share(tmp_path, "share")
    other = tmp_path.resolve() / "elsewhere"
    other.mkdir()
    await _refused(_src(root, local_roots_for(other)), no_io)


async def test_the_string_opened_is_checked_not_its_target(tmp_path: Path, no_io: NoIo) -> None:
    """A root reached through a symbolic link is checked as written: allowing the link's target
    does not allow the link (a check of ``realpath(root)`` would pass here)."""
    real = tmp_path.resolve() / "real"
    _share(real)
    link = tmp_path.resolve() / "link"
    link.symlink_to(real)
    await _refused(_src(link / "share", local_roots_for(real)), no_io)


async def test_a_listed_link_is_still_refused_by_the_opener(tmp_path: Path) -> None:
    """Allowing the link path itself passes the check, and then the backend's own rule (the
    parent's ``realpath`` is itself) refuses it: a check of ``realpath(root)`` would refuse it
    with ``LocalRootRefused`` instead."""
    real = tmp_path.resolve() / "real"
    _share(real)
    link = tmp_path.resolve() / "link"
    link.symlink_to(real)
    src = _src(link / "share", local_roots_for(link))
    for name, call in _calls(src).items():
        with pytest.raises(ConnectorError) as raised:
            await call()
        assert str(raised.value) == "the file share configuration is not valid", name


# --- accepted roots ----------------------------------------------------------------------


async def _lists(src: Source, root: Path) -> None:
    found = await support.discover(src)
    assert support.ids(found) == {"a.txt": (file_id(root / "a.txt"), "available", None)}
    fetched = await support.fetch(src, ItemRef(file_id(root / "a.txt"), "a.txt"))
    assert fetched.content == CANARY
    evidence = await FileShareConnector().permissions(
        src, ItemRef(file_id(root / "a.txt"), "a.txt")
    )
    assert evidence.principals  # evidence, whatever the modes grant


async def test_a_root_equal_to_an_allowed_root_works(tmp_path: Path) -> None:
    support.needs_known_evidence()
    root = _share(tmp_path)
    await _lists(_src(root, local_roots_for(root)), root)


async def test_a_root_under_an_allowed_root_works(tmp_path: Path) -> None:
    support.needs_known_evidence()
    root = _share(tmp_path / "deeper" / "still")
    await _lists(_src(root, local_roots_for(tmp_path.resolve())), root)


async def test_a_refusal_is_checked_on_every_call(tmp_path: Path) -> None:
    """The view is read on every contract call: the same configuration with another view is
    refused, and with the allowing one works again (nothing is cached)."""
    support.needs_known_evidence()
    root = _share(tmp_path)
    allowed = _src(root, local_roots_for(root))
    await _lists(allowed, root)
    refused = _src(root, no_local_roots())
    with pytest.raises(LocalRootRefused):
        await FileShareConnector().discover(refused)
    await _lists(allowed, root)
