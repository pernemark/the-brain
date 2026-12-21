"""The file-share connector (spec section 3, ``docs/work/M04-6.md``; security-critical).

A share is one directory tree under one configured root, one collection (``share``, named by the
optional config ``name``). Its backend (``backend.ShareBackend``) is a local directory here and an
SMB share from M04-10 on; every name, link, size and byte in a share is chosen by whoever can write
to it, so every access is contained under the root (``local_fs``, ``local_read``).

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

``permissions`` reports no evidence in this item (always ``PermissionUnknown``, so nothing from a
share is visible to anyone until M04-7). This package exports no ``ConnectorFactory`` and calls no
``register`` (M04-8 does), and it logs nothing.
"""

from __future__ import annotations

from brain.connectors.files.connector import FileShareConnector

__all__ = ["FileShareConnector"]
