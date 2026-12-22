"""The file-share connector (spec section 3, ``docs/work/M04-6.md``; security-critical).

A share is one directory tree under one configured root, one collection (``share``, named by the
optional config ``name``). Its backend (``backend.ShareBackend``) is a local directory here and an
SMB share from M04-10 on; every name, link, size and byte in a share is chosen by whoever can write
to it, so every access is contained under the root (``local_fs``, ``local_read``).

Local roots (``docs/work/M04-10.md`` decisions 2 and 3): the configured ``root`` is checked with
``source.local_roots.check`` (the operator's ``BRAIN_LOCAL_ROOTS``, M04-16) before any I/O on it,
on every contract call. ``discover``, ``changes`` and ``fetch`` raise the core's
``LocalRootRefused`` unchanged; ``permissions`` raises ``PermissionUnknown``. The covering allowed
root is the root's shortest prefix the list allows (``roots_policy``); every directory from it down
to the root must share its ``st_dev`` and mount id (``local_volume``), else the root is "root
unavailable". So when the operator lists both ``/srv`` and ``/srv/share`` and ``/srv/share`` is a
separate mount, a root under ``/srv/share`` is refused (its covering root is ``/srv``): the
operator lists only the inner root. This refuses more, never less.

Identity (decision 1): ``external_id`` is ``fid:<n>``, the backend's file id (local: ``st_ino``).
A rename keeps the id (the engine logs it ``renamed``). Accepted consequences: an editor that saves
by writing a new file and renaming it over the old one produces a new id (the old one is removed by
reconcile now, by sync from M04-8 on); an inode reused after a deletion looks like a rename with
new content (path, revision and evidence are all read again, so the citation stays right).

Hard links are not items (decision 2): a regular file with a link count other than 1 is listed
``skipped`` (``hard_link``) under its first path and never read. Symbolic links are never followed
(``symlink``); FIFOs, sockets and devices are never opened (``special_file``); mount points are not
crossed (``other_filesystem``).

Paths are the reversible escape of the raw names (``names_policy``); links are an operator-set web
``base_url`` followed by the escaped path (``links_policy``); revisions are ``sha256:`` of the
bytes read or a ``meta:`` marker under which nothing is returned (``scan_calc``). Change detection
is stateless (``passes``): a pass walks the whole tree and reports files whose ``ctime`` or
``mtime``, or an ancestor directory's ``ctime``, is at or after the previous pass's start minus the
backend's clock margin.

Operators keep ``page_size`` (default 100) at or below the engine's ``BRAIN_SYNC_BATCH_SIZE``: the
connector cannot read that setting, and a larger page stalls the source with ``BatchTooLarge``.

Permissions (``docs/work/M04-7.md``; D5: anything not established means no access).
``permissions`` gives evidence only when the optional config ``principal_host`` is set: the host or
identity domain whose numeric ids the share's owners and ACLs use. The operator declares it, the
connector never derives it, and two sources with the same host share principals, so one host is
declared only for shares whose ids mean the same accounts. Principals (decision 1) are
``fs:uid/<host>/<uid>``, ``fs:gid/<host>/<gid>`` and ``fs:other/<host>`` (every account of that
domain; never ``public``). A mapping provider gives a subject its ``fs:uid``, one ``fs:gid`` per
group it belongs to (primary and supplementary), and ``fs:other/<host>`` only if it is an account
of that domain.

Per node, the kernel's POSIX access check (owner, named users, the group class, other; named
entries and groups masked) for ``r`` on the file and ``x`` on every directory; principals cannot
express a denial, so a node where ``other`` or a group grants while a more specific entry does not
is unknown (decision 3). A principal is in the evidence when every directory from ``/`` (included)
through the root to the file's parent and the file grant it, directly or through ``other``
(decision 4). The evidence is unknown (``PermissionUnknown``) also for: no host or an invalid
configuration; a ref without a usable path or id; any backend error; an ACL the parser refuses or
that disagrees with the mode bits; an id of 4294967295 or an overflow id; another access-control
mechanism on any node (``system.nfs4_acl``, ``system.richacl``, ``security.NTACL``,
``user.NTACL``); a named-user entry for the owner (decision 5); uid or gid maps that are not the
identity map, an idmapped or unknown mount (decision 9); and a share whose nodes from the root down
are not on ``ext2``, ``ext3``, ``ext4``, ``xfs``, ``btrfs`` or ``tmpfs`` (decision 8), so a share
on a CIFS, FUSE or NFS mount stays invisible. Directories above the root are not type-checked: they
count with their mode and ACL as observed.

The local ``access`` reads, besides the M04-6 calls and each with ``O_RDONLY | O_NOFOLLOW |
O_NOCTTY | O_CLOEXEC`` and a bound (``local_proc``): once per call ``/proc/self/uid_map`` and
``/proc/self/gid_map`` (4096 bytes), ``/proc/sys/fs/overflowuid`` and ``overflowgid`` (64 bytes)
and, last, ``/proc/self/mountinfo`` (1 MiB; on a host whose ``mountinfo`` is larger every evidence
is unknown); once per node ``/proc/self/fdinfo/<n>`` of that node's own descriptor (4096 bytes).

Not reflected: root and ``CAP_DAC_*`` bypass, and MAC policies (SELinux, AppArmor). Not detected:
Samba's ``vfs_acl_tdb`` (NT ACLs in a database, not on the file) and an ``acl_xattr`` configured
with another attribute name; an operator who serves a directory over SMB with either must not also
configure it as a local share. ``FetchedItem``
``owner`` stays ``None``. This package exports no ``ConnectorFactory`` and calls no ``register``
(M04-8 does), and it logs nothing.
"""

from __future__ import annotations

from brain.connectors.files.connector import FileShareConnector

__all__ = ["FileShareConnector"]
