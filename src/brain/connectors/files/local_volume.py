"""No mount below the covering allowed root (blocking; ``docs/work/M04-10.md`` decision 3).

The operator's list (M04-16) allows a root and everything under it, lexically. A mount point
between an allowed root and the configured root (another filesystem, or a bind mount of the same
one) would bring a tree the operator did not list under an allowed path. So, right after
``local_fs.open_root`` and on the very descriptors it opened, every directory from the covering
allowed root (``roots_policy.covering``) down to the configured root must have the covering root's
``st_dev`` and its mount id (``mnt_id`` of the descriptor's ``/proc/self/fdinfo``, read by
``local_proc``). ``st_dev`` alone would pass a bind mount of the same filesystem. Anything else,
an unknown mount id included, closes the root: the call sees "root unavailable".

:func:`device` and :func:`mount` are the two reads, one per descriptor; tests replace them.
"""

from __future__ import annotations

import os

from brain.connectors.files import local_fs, local_proc, mount_calc
from brain.connectors.files.backend import BackendError, BackendFailure


def device(fd: int) -> int:
    """``st_dev`` of the open descriptor ``fd``; a failure is a backend error."""
    return local_fs.syscall(os.fstat, fd).st_dev


def mount(fd: int) -> int | None:
    """The mount id of the open descriptor ``fd``, or ``None`` when it cannot be read."""
    return local_proc.mount_id(fd)


def chain_from(root: local_fs.Root, covering_depth: int) -> tuple[int, ...]:
    """The descriptors of the covering root (``covering_depth`` components below ``/``) and every
    directory below it, the configured root last. Empty when the depth does not fit the chain."""
    fds = (*root.ancestors, root.fd)
    if type(covering_depth) is not int or not 1 <= covering_depth < len(fds):
        return ()
    return fds[covering_depth:]


def same_mount(root: local_fs.Root, covering_depth: int) -> bool:
    """True when every directory from the covering root to the configured root is on the
    covering root's volume and mount."""
    chain = chain_from(root, covering_depth)
    try:
        facts = [(device(fd), mount(fd)) for fd in chain]
    except BackendError:
        return False
    return mount_calc.one_mount(facts)


def open_within(path: str, covering_depth: int) -> local_fs.Root:
    """``local_fs.open_root(path)``, kept only if :func:`same_mount` holds; otherwise every
    descriptor is closed and :class:`BackendFailure` raised."""
    root = local_fs.open_root(path)
    kept = False
    try:
        kept = same_mount(root, covering_depth)
    finally:
        if not kept:
            local_fs.close_root(root)
    if not kept:
        raise BackendFailure
    return root
