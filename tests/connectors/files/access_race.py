"""Forced races in the access read of a directory (``docs/work/M04-23.md`` criteria 1 to 6).

:class:`Race` wraps ``local_access.get_attribute``: right after the ACL value of a watched
directory was read, and so before the second ``fstat`` of that read, it runs the step a test gives
it. Nothing depends on timing: a step that must move the directory's ``ctime`` is repeated until it
did (:func:`moves`), so the read sees a change. Synthetic trees only.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.connectors.files import local_access
from tests.connectors.files.acl_support import acl, set_acl

FIRST_GROUP, SECOND_GROUP = 5001, 5002  # synthetic: granted ``x`` by the named entry of an ACL
MAX_STEPS = 200  # a read without a bound ends here
_MAX_TRIES = 10_000_000


def closed_to_others(group: int) -> bytes:
    """A directory's ACL naming ``group``; the mode bits are 0750 whichever group it is."""
    return acl(7, 0, 0, mask=5, groups=[(group, 5)])


def moves(path: Path, step: Callable[[], None]) -> None:
    """Run ``step`` until the ``ctime`` of ``path`` moved (the kernel's clock may be coarse)."""
    before = os.stat(path).st_ctime_ns
    for _ in range(_MAX_TRIES):
        step()
        if os.stat(path).st_ctime_ns != before:
            return
    pytest.fail("the directory's ctime did not move")


def stir(directory: Path) -> None:
    """What another process does: an entry of ``directory`` is created and removed."""

    def step() -> None:
        entry = directory / "brain-other-process"
        entry.touch()
        entry.unlink()

    moves(directory, step)


def give_acl(directory: Path, group: int) -> None:
    """An ACL change under the same mode bits: only the ``ctime`` tells it."""
    mode = os.stat(directory).st_mode
    moves(directory, lambda: set_acl(directory, closed_to_others(group)))
    assert os.stat(directory).st_mode == mode


class Race:
    """``step(n)`` right after the ``n``-th read (from 1) of the ACL value of ``directory``."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, directory: Path, step: Callable[[int], None]
    ) -> None:
        self.reads = 0
        self.links: set[str] = set()  # ``/proc/self/fd/<n>`` of the descriptors it was read on
        self.step = step
        inode = os.stat(directory).st_ino
        real = local_access.get_attribute

        def get_attribute(link: str) -> bytes | None:
            value = real(link)
            if os.stat(link).st_ino == inode:
                self.reads += 1
                self.links.add(link)
                if self.reads > MAX_STEPS:
                    pytest.fail("a directory is read again without a bound")
                self.step(self.reads)
            return value

        monkeypatch.setattr(local_access, "get_attribute", get_attribute)

    def restart(self, step: Callable[[int], None] | None = None) -> None:
        self.reads = 0
        self.links.clear()
        if step is not None:
            self.step = step


def constant(directory: Path) -> Callable[[int], None]:
    """Another process that never rests: the directory is stirred in every read."""
    return lambda _n: stir(directory)


def once(action: Callable[[], None], at: int = 1) -> Callable[[int], None]:
    """``action`` in the ``at``-th read only."""

    def step(n: int) -> None:
        if n == at:
            action()

    return step


def alternating(directory: Path) -> Callable[[int], None]:
    """The ACL changes between two values in every read, always under the same mode bits."""
    return lambda n: give_acl(directory, SECOND_GROUP if n % 2 else FIRST_GROUP)


def quiet(_n: int) -> None:
    """Nothing happens."""
