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
from tests.connectors.files.acl_support import ATTRIBUTE, acl, set_acl

FIRST_GROUP, SECOND_GROUP = 5001, 5002  # synthetic: granted ``x`` by the named entry of an ACL
MAX_STEPS = 200  # a read without a bound ends here
_MAX_TRIES = 1_000_000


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
    """``step(n)`` right after the ``n``-th read (from 1) of the ACL value of ``directory``, and
    ``before(n)`` right before it."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, directory: Path, step: Callable[[int], None]
    ) -> None:
        self.reads = 0
        self.links: set[str] = set()  # ``/proc/self/fd/<n>`` of the descriptors it was read on
        self.step = step
        self.before: Callable[[int], None] = quiet
        inode = os.stat(directory).st_ino
        real = local_access.get_attribute

        def get_attribute(link: str) -> bytes | None:
            if os.stat(link).st_ino != inode:
                return real(link)
            self.reads += 1
            self.links.add(link)
            if self.reads > MAX_STEPS:
                pytest.fail("a directory is read again without a bound")
            self.before(self.reads)
            value = real(link)
            self.step(self.reads)
            return value

        monkeypatch.setattr(local_access, "get_attribute", get_attribute)

    def restart(self, step: Callable[[int], None] | None = None) -> None:
        self.reads = 0
        self.links.clear()
        if step is not None:
            self.step = step


def swap(race: Race, directory: Path, kind: str, times: int, stirred: bool = False) -> None:
    """In the first ``times`` reads the directory has other access while its ACL value is read, and
    its own again before the last ``fstat``: ``strip`` takes the ACL away (mode 0700), ``chown``
    gives another owner and an ACL naming another group. ``stirred``: an entry follows each."""
    status, own = os.stat(directory), os.getxattr(directory, ATTRIBUTE)

    def there() -> None:
        if kind == "strip":
            set_acl(directory, acl(7, 0, 0))
        else:
            os.chown(directory, 1234, -1)
            set_acl(directory, closed_to_others(SECOND_GROUP))

    def back() -> None:
        set_acl(directory, own)
        if kind == "chown":
            os.chown(directory, status.st_uid, -1)

    def before(n: int) -> None:
        if n <= times:
            moves(directory, there)

    def step(n: int) -> None:
        if n <= times:
            moves(directory, back)
            if stirred:
                stir(directory)

    race.before = before
    race.restart(step)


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


def alternating_and_stirred(directory: Path) -> Callable[[int], None]:
    """The same, with an entry made and removed after each change."""

    def step(n: int) -> None:
        give_acl(directory, SECOND_GROUP if n % 2 else FIRST_GROUP)
        stir(directory)

    return step


def quiet(_n: int) -> None:
    """Nothing happens."""
