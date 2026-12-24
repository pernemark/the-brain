"""A test-side writer over SMB (``docs/work/M04-20.md`` criteria 9 and 10): it creates files and
directories as the stand-in's account, which then owns them, and sets their DACL with a
descriptor of the test's own encoder (``nt_encode``), through ``SMB2 SET_INFO``.

It opens its own connection with the library directly, so nothing of the backend under test is
used. Everything is synthetic; the password is the stand-in's test password, never printed.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

from smbprotocol.connection import Connection
from smbprotocol.open import (
    CreateDisposition,
    CreateOptions,
    FileAttributes,
    ImpersonationLevel,
    InfoType,
    Open,
    ShareAccess,
    SMB2QueryInfoRequest,
    SMB2QueryInfoResponse,
    SMB2SetInfoRequest,
)
from smbprotocol.session import Session
from smbprotocol.tree import TreeConnect

from tests.connectors.files import nt_encode
from tests.connectors.files.smb_support import StandIn

FULL = 0x001F_01FF
READ_CONTROL = 0x0002_0000
WRITE_DAC = 0x0004_0000
FILE_READ_DATA = 0x0001
FILE_WRITE_DATA = 0x0002
FILE_READ_ATTRIBUTES = 0x0080
OWNER_AND_GROUP = 0x3
DACL = 0x4
SHARE_ALL = (
    ShareAccess.FILE_SHARE_READ | ShareAccess.FILE_SHARE_WRITE | ShareAccess.FILE_SHARE_DELETE
)


class SmbWriter:
    """Paths are ``/``-joined and relative to ``base``, a directory of the share."""

    def __init__(self, tree: Any, base: str) -> None:
        self._tree = tree
        self._base = base

    @contextlib.contextmanager
    def _open(self, path: str, access: int, disposition: int, options: int) -> Iterator[Any]:
        full = "/".join(p for p in (self._base, path) if p).replace("/", "\\")
        handle = Open(self._tree, full)
        handle.create(
            ImpersonationLevel.Impersonation,
            access,
            FileAttributes.FILE_ATTRIBUTE_NORMAL,
            SHARE_ALL,
            disposition,
            options,
        )
        try:
            yield handle
        finally:
            handle.close()

    def file(self, path: str, data: bytes = b"synthetic") -> None:
        """Create or overwrite in place (the id and the descriptor stay)."""
        with self._open(
            path,
            FILE_WRITE_DATA | FILE_READ_ATTRIBUTES,
            CreateDisposition.FILE_OVERWRITE_IF,
            CreateOptions.FILE_NON_DIRECTORY_FILE,
        ) as handle:
            if data:
                handle.write(data, 0)

    def directory(self, path: str) -> None:
        with self._open(
            path,
            FILE_READ_ATTRIBUTES,
            CreateDisposition.FILE_CREATE,
            CreateOptions.FILE_DIRECTORY_FILE,
        ):
            pass

    def read(self, path: str) -> bytes:
        """The file's bytes, as the server lets the account read them (at most 64 KiB)."""
        with self._open(
            path,
            FILE_READ_DATA,
            CreateDisposition.FILE_OPEN,
            CreateOptions.FILE_NON_DIRECTORY_FILE,
        ) as handle:
            return bytes(handle.read(0, 65536))

    def set_dacl(self, path: str, aces: Sequence[nt_encode.Ace], revision: int = 2) -> None:
        self.set_raw(path, nt_encode.descriptor(None, None, aces, revision=revision))

    def set_raw(self, path: str, descriptor: bytes) -> None:
        """Set the DACL of ``descriptor`` (one :meth:`descriptor` gave, to put it back)."""
        request = SMB2SetInfoRequest()
        request["info_type"] = InfoType.SMB2_0_INFO_SECURITY
        request["file_info_class"] = 0
        request["additional_information"] = DACL
        request["buffer"] = descriptor
        with self._open(path, WRITE_DAC | READ_CONTROL, CreateDisposition.FILE_OPEN, 0) as handle:
            request["file_id"] = handle.file_id
            self._send(request)

    def descriptor(self, path: str) -> bytes:
        request = SMB2QueryInfoRequest()
        request["info_type"] = InfoType.SMB2_0_INFO_SECURITY
        request["output_buffer_length"] = 65536
        request["additional_information"] = OWNER_AND_GROUP | DACL
        with self._open(path, READ_CONTROL, CreateDisposition.FILE_OPEN, 0) as handle:
            request["file_id"] = handle.file_id
            answer = SMB2QueryInfoResponse()
            answer.unpack(self._send(request)["data"].get_value())
        return bytes(answer["buffer"].get_value())

    def _send(self, request: Any) -> Any:
        connection = self._tree.session.connection
        sent = connection.send(request, self._tree.session.session_id, self._tree.tree_connect_id)
        return connection.receive(sent)


@contextlib.contextmanager
def writer(stand: StandIn, base: str = "") -> Iterator[SmbWriter]:
    connection = Connection(uuid.uuid4(), stand.host, stand.port, require_signing=True)
    connection.connect(timeout=30)
    try:
        session = Session(
            connection, stand.user, stand.password, require_encryption=True, auth_protocol="ntlm"
        )
        session.connect()
        tree = TreeConnect(session, f"\\\\{stand.host}\\{stand.share}")
        tree.connect()
        yield SmbWriter(tree, base)
    finally:
        connection.disconnect(close=True)
