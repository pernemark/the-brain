"""Attribute errors and per-node re-checks of the local ``access`` (``docs/work/M04-7.md``
criterion 4; D5).

An ``OSError`` is injected into the real ``os.getxattr``/``os.listxattr`` call that
``local_access`` makes, so its own wrappers (``get_attribute``, ``list_attributes``) map the
``errno``: ``ENODATA``, ``ENOTSUP`` and ``EOPNOTSUPP`` mean no ACL or no attribute, ``ERANGE``
``TooLarge``, ``EACCES`` and ``EPERM`` ``Unreadable``, anything else ``BackendFailure``. Every error
class makes ``permissions`` unknown. The second ``fstat`` of a node is patched to differ in one
fact at a time; each difference is ``Vanished``. Every tree is synthetic, every host under
``.test``.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_access
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    ItemAccess,
    TooLarge,
    Unreadable,
    Vanished,
    open_backend,
)
from brain.core.connector_api import ItemRef, PermissionEvidence, PermissionUnknown, Source
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.backend_conformance import posix
from tests.connectors.files.support import file_id, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
NONE_CODES = {"ENODATA": errno.ENODATA, "ENOTSUP": errno.ENOTSUP, "EOPNOTSUPP": errno.EOPNOTSUPP}
ERROR_CODES: dict[str, tuple[int, type[BackendError]]] = {
    "ERANGE": (errno.ERANGE, TooLarge),
    "EACCES": (errno.EACCES, Unreadable),
    "EPERM": (errno.EPERM, Unreadable),
    "EIO": (errno.EIO, BackendFailure),
    "ENOMEM": (errno.ENOMEM, BackendFailure),
    "E2BIG": (errno.E2BIG, BackendFailure),
}


FACTS = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_ctime_ns")
MAX_FSTATS = 1000  # a read without a bound ends here


class FaultyOs:
    """``os`` for ``local_access``: ``call`` (``getxattr`` or ``listxattr``) raises ``OSError``
    with ``code`` for the descriptor of the file ``target`` names; ``fstat`` can be changed on its
    second call for that file. Everything else is the real call."""

    def __init__(self, target: int) -> None:
        self.target = target
        self.failing: tuple[str, int] | None = None
        self.change: tuple[str, Any] | None = None
        self.fstats = 0
        self.raised = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)

    def _hit(self, link: str) -> bool:
        return os.stat(link).st_ino == self.target

    def _maybe_fail(self, call: str, link: str) -> None:
        if self.failing is not None and self.failing[0] == call and self._hit(link):
            self.raised += 1
            raise OSError(self.failing[1], os.strerror(self.failing[1]))

    def getxattr(self, link: str, attribute: str, *, follow_symlinks: bool = True) -> bytes:
        self._maybe_fail("getxattr", link)
        return os.getxattr(link, attribute, follow_symlinks=follow_symlinks)

    def listxattr(self, link: str, *, follow_symlinks: bool = True) -> list[str]:
        self._maybe_fail("listxattr", link)
        return os.listxattr(link, follow_symlinks=follow_symlinks)

    def fstat(self, fd: int) -> Any:
        status = os.fstat(fd)
        if status.st_ino != self.target or self.change is None:
            return status
        self.fstats += 1
        if self.fstats > MAX_FSTATS:
            pytest.fail("a node is read again without a bound")
        if self.fstats % 2:
            return status  # the first fstat of the node
        facts = {name: getattr(status, name) for name in (*FACTS, "st_mtime_ns")}
        field, value = self.change
        facts[field] = value(facts[field])
        return SimpleNamespace(**facts)


@pytest.fixture
def tree(root: Path) -> tuple[Path, ItemRef]:
    if not acl_supported(root):
        pytest.skip("the test directory's filesystem stores no POSIX ACL")
    root.chmod(0o755)
    file = write(root, "a/f.txt", b"synthetic")
    # GROUP_OBJ ---, MASK r--, a named group r--: the mode reads 0o640, so the mode bits alone
    # would grant the owning group, which the ACL denies.
    set_acl(file, acl(6, 0, 0, mask=4, groups=[(5001, 4)]))
    return root, ItemRef(file_id(file), "a/f.txt")


@pytest.fixture
def faulty(monkeypatch: pytest.MonkeyPatch, tree: tuple[Path, ItemRef]) -> FaultyOs:
    fake = FaultyOs(int(tree[1].external_id[4:]))
    monkeypatch.setattr(local_access, "os", fake)
    return fake


def _src(root: Path) -> Source:
    return support.source(root, principal_host=HOST)


async def _access(src: Source, ref: ItemRef) -> ItemAccess:
    async with open_backend(src) as backend:
        names = tuple(str(ref.path).split("/"))
        return posix(await backend.access(names, int(ref.external_id[4:])))


async def _unknown(src: Source, ref: ItemRef) -> None:
    with pytest.raises(PermissionUnknown) as raised:
        await FileShareConnector().permissions(src, ref)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


async def test_without_a_fault_the_acl_is_read(
    tree: tuple[Path, ItemRef], faulty: FaultyOs
) -> None:
    support.needs_known_evidence()
    root, ref = tree
    found = await _access(_src(root), ref)
    assert found.nodes[-1].acl is not None
    assert isinstance(await FileShareConnector().permissions(_src(root), ref), PermissionEvidence)
    assert faulty.raised == 0


@pytest.mark.parametrize("call", ["getxattr", "listxattr"])
@pytest.mark.parametrize("name", ERROR_CODES)
async def test_an_attribute_error_is_its_backend_error(
    tree: tuple[Path, ItemRef], faulty: FaultyOs, call: str, name: str
) -> None:
    root, ref = tree
    code, error = ERROR_CODES[name]
    faulty.failing = (call, code)
    with pytest.raises(BackendError) as raised:
        await _access(_src(root), ref)
    assert type(raised.value) is error
    await _unknown(_src(root), ref)
    assert faulty.raised == 2


@pytest.mark.parametrize("name", NONE_CODES)
async def test_no_such_acl(tree: tuple[Path, ItemRef], faulty: FaultyOs, name: str) -> None:
    root, ref = tree
    faulty.failing = ("getxattr", NONE_CODES[name])
    found = await _access(_src(root), ref)
    assert found.nodes[-1].acl is None  # the node then counts by its mode bits
    assert faulty.raised == 1


@pytest.mark.parametrize("name", NONE_CODES)
async def test_no_attribute_names(tree: tuple[Path, ItemRef], faulty: FaultyOs, name: str) -> None:
    support.needs_known_evidence()
    root, ref = tree
    faulty.failing = ("listxattr", NONE_CODES[name])
    found = await _access(_src(root), ref)
    assert found.nodes[-1].other_mechanism is False
    assert found.nodes[-1].acl is not None
    assert isinstance(await FileShareConnector().permissions(_src(root), ref), PermissionEvidence)
    assert faulty.raised == 2


CHANGES: dict[str, tuple[str, Any]] = {
    "mode": ("st_mode", lambda v: v ^ 0o004),
    "owner": ("st_uid", lambda v: v + 1),
    "group": ("st_gid", lambda v: v + 1),
    "ctime": ("st_ctime_ns", lambda v: v + 1),
    "inode": ("st_ino", lambda v: v + 1),
    "device": ("st_dev", lambda v: v + 1),
}


@pytest.mark.parametrize("name", CHANGES)
async def test_a_fact_changed_between_the_two_fstats(
    tree: tuple[Path, ItemRef], faulty: FaultyOs, name: str
) -> None:
    root, ref = tree
    faulty.change = CHANGES[name]
    with pytest.raises(Vanished):
        await _access(_src(root), ref)
    await _unknown(_src(root), ref)
    assert faulty.fstats == 4  # two per call, the second one changed


async def test_unchanged_fstats_give_evidence(tree: tuple[Path, ItemRef], faulty: FaultyOs) -> None:
    support.needs_known_evidence()
    root, ref = tree
    faulty.change = ("st_mode", lambda v: v)
    await _access(_src(root), ref)
    assert isinstance(await FileShareConnector().permissions(_src(root), ref), PermissionEvidence)
    assert faulty.fstats == 4
