"""The local backend's ``access`` (blocking; ``docs/work/M04-7.md`` decisions 6, 9, 10 and
criterion 4).

Every node is read on its own descriptor, never by path:

1. ``/``, every directory above the root and the root itself from the descriptors of the call's
   component-wise root open (``local_fs.Root``), read while each is open;
2. each directory of the path from the call's root descriptor, one checked component at a time
   (``local_fs.open_dir``), and the file with ``O_PATH | O_NOFOLLOW | O_CLOEXEC``, checked to be a
   regular file with the requested id, on the root's volume and mount, with one link
   (``local_read.open_path``); the file is never opened for reading;
3. per node (:func:`read_node`): ``fstat``; the attribute names and the
   ``system.posix_acl_access`` value through ``/proc/self/fd/<n>`` of that descriptor with
   ``follow_symlinks=True`` (the magic link resolves to the descriptor's own file); ``fstat``
   again, a changed device, inode, mode, owner or group being :class:`Vanished`, and for a file a
   changed ``ctime`` too. A directory's ``ctime`` also moves with every entry made or removed in
   it, so a directory of which only that moved is read again, at most :data:`MAX_READS` times in
   all (:func:`_read_settled`; ``docs/work/M04-23.md`` and its amendments); then the
   mount id from the descriptor's own ``fdinfo`` (once per node, however often it is read; for a
   node below the root, the read that step 2 compared with the root's, ``docs/work/M04-21.md``);
4. the M04-6 re-lookup of every segment from the root descriptor, then the chain from ``/``
   opened again component-wise, each ``(st_dev, st_ino)`` equal to the one read (else
   :class:`Vanished`);
5. the maps and overflow ids, then ``mountinfo`` last, while every node's descriptor is still
   open (a mount id is not reused while a descriptor on that mount is held).

``access`` also says whether the facts held at one moment (``docs/work/M12-105.md`` decision 5):
after the file's read each directory is read once more (:func:`_as_read`). Each read that counted
must have been quiet. A difference, also a new entry, is no error: the word is left out.

Attribute errors: ``ENODATA`` and ``ENOTSUP``/``EOPNOTSUPP`` mean no ACL; ``ERANGE`` and a value
over 65536 bytes :class:`TooLarge`; ``EACCES``/``EPERM`` :class:`Unreadable`; anything else
:class:`BackendFailure`. Every descriptor this call opened is closed in ``finally``.
"""

from __future__ import annotations

import errno
import os
import stat
from dataclasses import dataclass, replace

from brain.connectors.files import local_proc
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    ItemAccess,
    NodeAccess,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.local_fs import (
    Descriptors,
    Root,
    Volume,
    chain,
    enter_root,
    open_dir,
    syscall,
)
from brain.connectors.files.local_read import PROC_FD, open_path, recheck

ACL_ATTRIBUTE = "system.posix_acl_access"
# Decision 5: attributes of an access-control mechanism the evidence does not model.
OTHER_MECHANISMS = frozenset({"system.nfs4_acl", "system.richacl", "security.NTACL", "user.NTACL"})
MAX_ACL_BYTES = 65536
MAX_READS = 8  # of one directory in one call, without a pause between them
_NONE = (errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP)
_DENIED = (errno.EACCES, errno.EPERM)


def _attribute_error(code: int | None) -> type[BackendError] | None:
    """The backend error for an attribute call's ``errno``; ``None`` for "no such attribute"."""
    if code in _NONE:
        return None
    if code == errno.ERANGE:
        return TooLarge
    if code in _DENIED:
        return Unreadable
    return BackendFailure


def list_attributes(link: str) -> list[str]:
    failure: type[BackendError] | None = None
    try:
        return os.listxattr(link, follow_symlinks=True)
    except OSError as error:
        failure = _attribute_error(error.errno)
    if failure is not None:
        raise failure()
    return []


def get_attribute(link: str) -> bytes | None:
    failure: type[BackendError] | None = None
    try:
        return os.getxattr(link, ACL_ATTRIBUTE, follow_symlinks=True)
    except OSError as error:
        failure = _attribute_error(error.errno)
    if failure is not None:
        raise failure()
    return None


def _lasting(status: os.stat_result) -> tuple[int, ...]:
    """The facts another entry's activity in a directory does not move: all but ``ctime``."""
    return (status.st_dev, status.st_ino, status.st_mode, status.st_uid, status.st_gid)


@dataclass(frozen=True)
class _Reading:
    """One read of a node: ``fstat``, the attribute names, the ACL value, ``fstat`` (the last one
    is ``status``). Its two ``fstat`` agree on every lasting fact."""

    status: os.stat_result
    acl: bytes | None
    other_mechanism: bool
    still: bool  # the two agree on ``ctime`` too

    def by_entries(self) -> bool:
        """Whether the last change of the directory was an entry made, removed or renamed: that
        sets both times to one value; ``chmod``, ``chown`` and an ACL change move ``ctime`` only."""
        return self.status.st_mtime_ns == self.status.st_ctime_ns

    def facts(self) -> tuple[tuple[int, ...], bytes | None, bool]:
        return _lasting(self.status), self.acl, self.other_mechanism


def _read_once(fd: int, kind: str) -> _Reading:
    before = syscall(os.fstat, fd)
    wanted = stat.S_ISDIR if kind == "directory" else stat.S_ISREG
    if kind not in ("directory", "file") or not wanted(before.st_mode):
        raise Vanished
    link = f"{PROC_FD}{fd}"
    names = list_attributes(link)
    acl = get_attribute(link)
    if acl is not None and len(acl) > MAX_ACL_BYTES:
        raise TooLarge
    after = syscall(os.fstat, fd)
    if _lasting(before) != _lasting(after):
        raise Vanished  # changed while it was read
    other_mechanism = any(name in OTHER_MECHANISMS for name in names)
    return _Reading(after, acl, other_mechanism, before.st_ctime_ns == after.st_ctime_ns)


def _read_settled(fd: int, kind: str) -> _Reading:
    """The read of the node that counts (``docs/work/M04-23.md`` decisions 1, 2 and 4, as amended
    on 2026-12-24).

    A read during which the ``ctime`` stood still counts. For a file any other is
    :class:`Vanished`. For a directory, a read during which only the ``ctime`` moved counts when it
    ended in entry activity (:meth:`_Reading.by_entries`) and the read directly before it did too,
    with the same facts. Equal facts alone prove nothing: access swapped and swapped back inside
    both reads gives the same mixture twice, but leaves the ``ctime`` alone moved. A read that
    ended in such a change is never accepted and never compared with. When no read counts, the
    error is :class:`BackendFailure`: the evidence is unknown, never what it was before.

    Limit: access facts that change around the ACL value in two reads in a row, each time with
    entry activity after them and before the last ``fstat``, can give a mixture. The next pass that
    reads the directory undisturbed corrects it.
    """
    previous: _Reading | None = None
    for _ in range(MAX_READS):
        reading = _read_once(fd, kind)
        if reading.still:
            return reading
        if kind != "directory":
            raise Vanished
        if not reading.by_entries():
            previous = None
            continue
        if previous is not None and previous.facts() == reading.facts():
            return reading
        previous = reading
    raise BackendFailure


def read_node(fd: int, kind: str) -> tuple[NodeAccess, os.stat_result]:
    """The facts of the node open as ``fd`` (a directory or a regular file, as ``kind`` says), its
    mount id left unknown: the caller sets it, from the one read of the descriptor's ``fdinfo``."""
    reading = _read_settled(fd, kind)
    status = reading.status
    node = NodeAccess(
        kind="file" if kind == "file" else "directory",
        uid=status.st_uid,
        gid=status.st_gid,
        mode=status.st_mode & 0o777,
        ctime_ns=status.st_ctime_ns,
        acl=reading.acl,
        other_mechanism=reading.other_mechanism,
        mount_id=None,
        quiet=reading.still,
    )
    return node, status


Held = tuple[int, NodeAccess, os.stat_result]  # a directory's descriptor and the read that counted


def _as_read(fd: int, node: NodeAccess, status: os.stat_result) -> bool:
    """Whether the directory open as ``fd`` is as at the read that counted. The list is compared
    too: a file system's times can be too coarse to show that it changed."""
    try:
        now = _read_once(fd, "directory")
    except BackendError:
        return False
    return (
        now.still
        and now.status.st_ctime_ns == node.ctime_ns
        and _lasting(now.status) == _lasting(status)
        and now.acl == node.acl
        and now.other_mechanism == node.other_mechanism
    )


def _at_one_moment(directories: list[Held], file: NodeAccess) -> bool:
    """Asked after the file's read. A ``ctime`` of 0 is no time and proves nothing."""
    nodes = [node for _, node, _ in directories] + [file]
    if not all(node.quiet and node.ctime_ns != 0 for node in nodes):
        return False
    return all(_as_read(fd, node, status) for fd, node, status in directories)


def _on_root_mount(node: NodeAccess, volume: Volume) -> NodeAccess:
    """``node``, below the root, with its mount id: ``open_dir`` or ``open_path`` read it from this
    descriptor and found it equal to the root's, and a descriptor's mount never changes."""
    return replace(node, mount_id=volume.mnt)


def recheck_chain(scope: Descriptors, path: str, expected: list[os.stat_result]) -> None:
    """The chain from ``/`` to the root, opened again component-wise, is still the one read."""
    if not path.startswith("/"):
        raise BackendFailure
    fds = chain(scope, path)
    if len(fds) != len(expected):
        raise Vanished
    for fd, status in zip(fds, expected, strict=True):
        now = syscall(os.fstat, fd)
        if (now.st_dev, now.st_ino) != (status.st_dev, status.st_ino):
            raise Vanished


def _above(root: Root) -> list[Held]:
    held: list[Held] = []
    for fd in (*root.ancestors, root.fd):
        node, status = read_node(fd, "directory")
        held.append((fd, replace(node, mount_id=local_proc.mount_id(fd)), status))
    last = held[-1][2]
    if (last.st_dev, last.st_ino) != (root.dev, root.ino):
        raise BackendFailure  # not the root this call opened
    return held


def _call_facts(nodes: list[NodeAccess]) -> ItemAccess:
    """The call-wide facts (step 5), read while every node's descriptor is still open."""
    uid_map, gid_map = local_proc.uid_map(), local_proc.gid_map()
    overflow_uid, overflow_gid = local_proc.overflow_uid(), local_proc.overflow_gid()
    mountinfo = local_proc.mountinfo()  # last, with every node's descriptor still open
    return ItemAccess(uid_map, gid_map, mountinfo, overflow_uid, overflow_gid, tuple(nodes))


def root_access(root: Root) -> ItemAccess:
    """Steps 1, 3, 4 (the chain only) and 5 for ``/`` down to the root
    (``ShareBackend.root_access``; ``docs/work/M04-8.md`` decision 6)."""
    scope = Descriptors()
    try:
        above = _above(root)
        recheck_chain(scope, root.path, [status for _, _, status in above])
        return _call_facts([node for _, node, _ in above])
    finally:
        scope.close_all()


def access(root: Root, names: tuple[str, ...], file_id: int) -> ItemAccess:
    if not names:
        raise Vanished
    scope = Descriptors()
    try:
        directories = _above(root)
        above = [status for _, _, status in directories]
        root_fd, volume = enter_root(scope, root)
        path: list[tuple[str, int, os.stat_result]] = []
        parent = root_fd
        for name in names[:-1]:
            parent, opened = open_dir(scope, parent, name, volume)
            path.append((name, parent, opened))
            node, status = read_node(parent, "directory")
            directories.append((parent, _on_root_mount(node, volume), status))
        path_fd, opened = open_path(scope, parent, names[-1], file_id, volume)
        path.append((names[-1], path_fd, opened))
        file = _on_root_mount(read_node(path_fd, "file")[0], volume)
        recheck(root_fd, path)
        recheck_chain(scope, root.path, above)
        word = _at_one_moment(directories, file)
        nodes = [node for _, node, _ in directories]
        return replace(_call_facts([*nodes, file]), at_one_moment=word)
    finally:
        scope.close_all()
