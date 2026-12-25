"""The file-share connector (spec section 3, ``docs/work/M04-6.md``; security-critical).

A share is one directory tree under one configured root, one collection (``share``, named by the
optional config ``name``). Its backend (``backend.ShareBackend``) is a local directory or, with
``backend = "smb"``, an SMB share (``docs/work/M04-20.md``, below); every name, link, size and
byte in a share is chosen by whoever can write to it, so every access is contained under the root
(``local_fs``, ``local_read``; ``smb_paths``).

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
crossed (``other_filesystem``). In a local share this is any directory or regular file
whose ``st_dev`` or mount id is not the root's, so a bind mount of the same filesystem counts, also
one of a single file; the mount is checked in the listing, by the sweep, and again on every
descriptor a listing, a read or an evidence read uses. A mount id that cannot be read never passes,
and a known file it stops passing for is reported ``deleted`` (``docs/work/M04-21.md``).

Paths are the reversible escape of the raw names (``names_policy``); links are an operator-set web
``base_url`` followed by the escaped path (``links_policy``); revisions are ``sha256:`` of the
bytes read or a ``meta:`` marker under which nothing is returned (``scan_calc``). Change detection
is stateless (``passes``): a pass walks the whole tree and reports files whose ``ctime`` or
``mtime``, or an ancestor directory's ``ctime``, is at or after the previous pass's start minus the
backend's clock margin. When its walk missed something (a directory that could not be listed, a
known file that gave no result) the sweep of the same pass deletes what lies below a refused
directory and reads every other known file again, so none keeps earlier evidence
(``docs/work/M04-24.md``). A file in the state it knows is reported too while the
catalog holds a grant other than the one the pass read (``kind_policy``, ``docs/work/M04-26.md``).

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
``owner`` stays ``None``.

The SMB backend (``docs/work/M04-20.md``; ``smb_backend``, ``smb_ops``, ``smb_paths``,
``smb_transport``):

- *Library.* Only ``smb_transport`` imports ``smbprotocol`` (its low-level API) and only when a
  source is opened; the high-level ``smbclient`` is never used. Both versions are pinned.
- *Session.* One connection for each contract call, to the addresses ``source.fetcher.pin`` gives
  for ``host`` (an operator's ``BRAIN_FETCH_ALLOW`` entry is needed), SMB 3.1.1 with encryption,
  NTLMv2, never a guest. After the session is set up, only encrypted frames of that session are
  acted on; no frame over ``smb_frame_policy.FRAME_CAP`` is read; the final setup response's
  signature, and so the whole negotiation, is checked. The password is read from its secret on
  every call. Time-outs: 10 seconds to connect and negotiate, 60 for the rest of the
  session's setup and 60 for each later request, however often the server says it is still
  working; past one, or when the call is cancelled, the socket is ended.
- *Containment.* SMB opens by path, so every directory from the share root down is opened in turn
  without following a reparse point, and each handle's kind, own name, volume and id are checked,
  again after the use; the library's own symbolic-link redirect is off. A junction the
  server follows and names, a swap or a link is ``Vanished``. A file the server lists under
  another name than its own (Samba's alias for ``CON`` or ``a:b``) is ``skipped``.
  ``discover`` (``docs/work/M12-71.md``) and the walk and the sweep of a pass
  (``docs/work/M04-25.md``) take their files in groups of at most 250 (``groups``). Within a group
  ``access``, ``stat_path`` and ``read_file`` check each directory above their files once and keep
  its id, ``ChangeTime`` and attributes (``smb_facts``); the file itself is opened and checked
  every time. After the last file every such directory is opened again with all checks and must be
  as it was; the ``ChangeTime``, where the server moves it (see "Windows servers"), also shows a
  swap that was undone. Only then does anything of the group count, a revision included:
  otherwise its result is dropped and the files are done again
  one by one, each with its own re-check. Nothing is kept after a group. ``list_directory`` and
  ``root_access`` never use it, and ``permissions`` and ``fetch`` begin none; ``permissions_of``
  (``docs/work/M12-73.md``) reads the evidence of up to 250 files as one group, on one connection.
- *Windows servers are not verified.* The name check, which refuses a junction the server follows
  on the way to a file, is shown against a test seam and not against a Windows server. Until a
  recorded test against one shows that it holds, a share on a Windows server must hold no junction
  and no mount point that a share user can create; the operator sees to that. A swap undone within
  a group shows only by a ``ChangeTime`` that moved. Where the server's clock is too coarse for
  that, or a client may set the time itself (on NTFS with ``FILE_WRITE_ATTRIBUTES``, by the
  protocol documents; not tested), such a group is confirmed, for all of its files.
- *Evidence.* The DACL of every node (``sd_calc``, ``nt_calc``): read on the file and traverse on
  every directory from the share root down, together with ``share_access``. A principal is
  ``fs:sid/<principal_host>/<SID>``. A deny entry for the right asked for, a generic bit in an
  entry, a SID whose members depend on the request or the way of logging on, a missing or refused
  descriptor: unknown, so no access. In a group a directory's descriptor is read once, and compared
  with a second reading before the group counts, so evidence is from descriptors that held for
  the whole group; the evidence the core stores comes from ``permissions`` and ``permissions_of``:
  read for that call, and the file itself, with its own time, once for each answer.
  A descriptor counts only when the node's ``ChangeTime`` and attributes stood still while it was
  read. A directory in which entries come and go is read again for that, at most 8 times on one
  handle, else its files have no evidence in that pass (``docs/work/M12-43.md``); a file is read
  once.
  Everyone, Network and Authenticated Users stand for each
  other and never become ``public``.
- *The mapping provider's obligation.* A subject holds ``fs:sid/<host>/<SID>`` for its own SID and
  for each group SID its token holds on that server, well-known and ``BUILTIN`` groups included,
  as the server builds the token for a network logon over SMB: never an interactive, service or
  batch token. It holds the three universal SIDs (``S-1-1-0``, ``S-1-5-2``, ``S-1-5-11``) only if
  it is an account of that identity domain. Anything wider opens every file Everyone may read.
- *What the client cannot see is the operator's part.* ``share_access`` (without it nothing in the
  share is visible) lists the SIDs the share admits, at most as wide as everything the server
  enforces that the backend does not read: the share-level permission; central access policies
  and mandatory labels, which are in the SACL the backend never asks for; on Samba ``valid users``,
  ``invalid users``, ``read list``, ``hosts allow`` and ``hosts deny``; and, with ``acl_xattr``
  without ``ignore system acls``, the POSIX modes and ACLs. The share uses no ``force user`` or
  ``force group``; a Samba share has ``follow symlinks = no`` and ``wide links = no``; one
  ``principal_host`` names one identity domain. Privileges on the server (backup, take ownership,
  ``admin users``) are not reflected.
- *Environment.* A process environment that weakens NTLM or loads a logging configuration
  (``LM_COMPAT_LEVEL`` other than 3 to 5, ``NTLM_ALLOW_WEAK_KEYS`` other than 0,
  ``PYSPNEGO_LOG_CFG``; ``smb_env_policy``) is refused before the library is imported; the error
  names the variable.

This package exports no ``ConnectorFactory`` and calls no ``register``
(M04-8 does), and it logs nothing.
"""

from __future__ import annotations

from brain.connectors.files.connector import FileShareConnector

__all__ = ["FileShareConnector"]
