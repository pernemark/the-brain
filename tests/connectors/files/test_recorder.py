"""The recorder catches every violation it is meant to (``docs/work/M04-7.md`` criterion 4).

Each case drives :class:`OsRecorder` directly with the call a faulty ``access`` would make, and
expects exactly one recorded violation; the allowed calls record none.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.connectors.files.recorder import PROC_FLAGS, OsRecorder

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@pytest.fixture
def rec(tmp_path: Path) -> OsRecorder:
    return OsRecorder(os, str(tmp_path))


def _held(rec: OsRecorder, tmp_path: Path) -> int:
    """A descriptor the "backend" opened through the recorder and checked."""
    fd = rec.open("/", DIR_FLAGS)
    for part in tmp_path.resolve().parts[1:]:
        fd = rec.open(os.fsencode(part), DIR_FLAGS, dir_fd=fd)
    rec.fstat(fd)
    return fd


def _read_all(rec: OsRecorder, path: str, size: int) -> None:
    fd = rec.open(path, PROC_FLAGS)
    try:
        rec.read(fd, size)
    finally:
        rec.close(fd)


def _close_all(rec: OsRecorder) -> None:
    for fd in list(rec.opened):
        rec.close(fd)


def test_allowed_calls_record_nothing(rec: OsRecorder, tmp_path: Path) -> None:
    fd = _held(rec, tmp_path)
    rec.begin_access()
    rec.listxattr(f"/proc/self/fd/{fd}", follow_symlinks=True)
    with contextlib.suppress(OSError):  # no ACL on the directory
        rec.getxattr(f"/proc/self/fd/{fd}", "system.posix_acl_access", follow_symlinks=True)
    _read_all(rec, f"/proc/self/fdinfo/{fd}", 4097)
    for path, bound in (
        ("/proc/self/uid_map", 4096),
        ("/proc/self/gid_map", 4096),
        ("/proc/sys/fs/overflowuid", 64),
        ("/proc/sys/fs/overflowgid", 64),
        ("/proc/self/mountinfo", 1024 * 1024),
    ):
        _read_all(rec, path, bound + 1)
    rec.end_access()
    _close_all(rec)
    assert rec.violations == []
    assert [path for _, path, _ in rec.events][-1] == "/proc/self/mountinfo"


def _one_violation(rec: OsRecorder, call: Callable[[], object]) -> None:
    with contextlib.suppress(OSError):
        call()
    assert len(rec.violations) == 1, rec.violations


def test_a_sixth_proc_file(rec: OsRecorder) -> None:
    rec.begin_access()
    _one_violation(rec, lambda: _read_all(rec, "/proc/self/status", 100))


def test_a_proc_file_opened_twice(rec: OsRecorder) -> None:
    rec.begin_access()
    _read_all(rec, "/proc/self/uid_map", 100)
    _one_violation(rec, lambda: _read_all(rec, "/proc/self/uid_map", 100))


def test_a_proc_file_again_in_a_new_call_is_allowed(rec: OsRecorder) -> None:
    for _ in range(2):
        rec.begin_access()
        _read_all(rec, "/proc/self/uid_map", 100)
        rec.end_access()
    assert rec.violations == []


def test_a_proc_file_outside_an_access_call(rec: OsRecorder) -> None:
    _one_violation(rec, lambda: _read_all(rec, "/proc/self/uid_map", 100))


@pytest.mark.parametrize(
    "flags",
    [PROC_FLAGS | os.O_WRONLY, PROC_FLAGS | os.O_CREAT, os.O_RDONLY, PROC_FLAGS & ~os.O_NOFOLLOW],
    ids=["write", "create", "bare", "following"],
)
def test_proc_flags(rec: OsRecorder, flags: int) -> None:
    rec.begin_access()

    def opening() -> None:
        fd = rec.open("/proc/self/uid_map", flags)
        rec.close(fd)

    _one_violation(rec, opening)


def test_a_read_past_the_bound(rec: OsRecorder) -> None:
    rec.begin_access()
    _one_violation(rec, lambda: _read_all(rec, "/proc/self/mountinfo", 1024 * 1024 + 2))


def test_reads_past_the_bound_in_steps(rec: OsRecorder) -> None:
    rec.begin_access()

    def stepping() -> None:
        fd = rec.open("/proc/sys/fs/overflowuid", PROC_FLAGS)
        try:
            data = rec.read(fd, 65)  # the whole bound + 1
            rec.read(fd, 65 - len(data) + 1)  # one byte more than allowed in all
        finally:
            rec.close(fd)

    _one_violation(rec, stepping)


def test_a_proc_file_left_open(rec: OsRecorder) -> None:
    rec.begin_access()
    fd = rec.open("/proc/self/uid_map", PROC_FLAGS)
    try:
        _one_violation(rec, rec.end_access)
    finally:
        os.close(fd)


def test_fdinfo_of_a_closed_descriptor(rec: OsRecorder, tmp_path: Path) -> None:
    fd = _held(rec, tmp_path)
    _close_all(rec)
    rec.begin_access()
    _one_violation(rec, lambda: _read_all(rec, f"/proc/self/fdinfo/{fd}", 100))


def test_fdinfo_of_a_descriptor_never_opened(rec: OsRecorder) -> None:
    rec.begin_access()
    _one_violation(rec, lambda: _read_all(rec, "/proc/self/fdinfo/0", 100))


def test_fdinfo_of_a_duplicate(rec: OsRecorder, tmp_path: Path) -> None:
    fd = _held(rec, tmp_path)
    copy = os.dup(fd)
    rec.begin_access()
    try:
        _one_violation(rec, lambda: _read_all(rec, f"/proc/self/fdinfo/{copy}", 100))
    finally:
        os.close(copy)
        _close_all(rec)


def test_fdinfo_twice(rec: OsRecorder, tmp_path: Path) -> None:
    fd = _held(rec, tmp_path)
    rec.begin_access()
    _read_all(rec, f"/proc/self/fdinfo/{fd}", 100)
    _one_violation(rec, lambda: _read_all(rec, f"/proc/self/fdinfo/{fd}", 100))
    _close_all(rec)


def test_attributes_without_following_the_magic_link(rec: OsRecorder, tmp_path: Path) -> None:
    fd = _held(rec, tmp_path)
    _one_violation(
        rec,
        lambda: rec.getxattr(
            f"/proc/self/fd/{fd}", "system.posix_acl_access", follow_symlinks=False
        ),
    )
    _close_all(rec)


def test_attributes_by_path(rec: OsRecorder, tmp_path: Path) -> None:
    _one_violation(rec, lambda: rec.listxattr(str(tmp_path), follow_symlinks=True))


def test_attributes_of_an_unchecked_descriptor(rec: OsRecorder, tmp_path: Path) -> None:
    fd = rec.open("/", DIR_FLAGS)  # opened, never fstat-ed
    _one_violation(rec, lambda: rec.listxattr(f"/proc/self/fd/{fd}", follow_symlinks=True))
    _close_all(rec)


def test_another_attribute(rec: OsRecorder, tmp_path: Path) -> None:
    fd = _held(rec, tmp_path)
    _one_violation(
        rec, lambda: rec.getxattr(f"/proc/self/fd/{fd}", "user.other", follow_symlinks=True)
    )
    _close_all(rec)


def test_a_directory_component_without_nofollow(rec: OsRecorder, tmp_path: Path) -> None:
    fd = rec.open("/", DIR_FLAGS)

    def opening() -> None:
        rec.open(
            os.fsencode(tmp_path.resolve().parts[1]),
            os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
            dir_fd=fd,
        )

    _one_violation(rec, opening)
    _close_all(rec)


def test_an_absolute_path(rec: OsRecorder, tmp_path: Path) -> None:
    def opening() -> None:
        rec.close(rec.open(str(tmp_path), DIR_FLAGS))

    _one_violation(rec, opening)
