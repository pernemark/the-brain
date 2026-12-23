"""The SMB requests the backend makes, as a protocol over plain values (``docs/work/M04-20.md``
decisions 4 to 6).

``smb_transport.Wire`` implements it over the library; tests wrap it to make a server traverse a
junction or swap a file (the seams of criterion 5). Nothing here imports the library, so the
backend's containment (``smb_paths``) sees only these types.

A request answered with a status raises :class:`WireStatus` (the NT status only, no text from
the server); anything else (a refused frame, a dropped connection, a time-out, a response that
does not parse within its bound) raises :class:`WireFailure`.
"""

from __future__ import annotations

import struct
from typing import Protocol

from brain.connectors.files.smb_info_calc import Created

# Access masks, create options and information classes the backend uses (MS-SMB2, MS-FSCC).
FILE_READ_DATA = 0x0000_0001  # FILE_LIST_DIRECTORY on a directory
FILE_READ_ATTRIBUTES = 0x0000_0080
READ_CONTROL = 0x0002_0000
FILE_DIRECTORY_FILE = 0x0000_0001
FILE_NON_DIRECTORY_FILE = 0x0000_0040
FILE_OPEN_REPARSE_POINT = 0x0020_0000
INFO_FILE = 1
INFO_FILESYSTEM = 2
INFO_SECURITY = 3
FILE_BASIC = 4
FILE_STANDARD = 5
FILE_INTERNAL = 6
FILE_NAME = 9
FILE_NORMALIZED_NAME = 48
FS_VOLUME = 1
OWNER_GROUP_DACL = 0x7
DIRECTORY_PAGE = 65_536
DESCRIPTOR_LIMIT = 65_536
NAME_LIMIT = 65_536  # one credit; a longer name (over 32766 units) is refused
SMALL_LIMIT = 1024


class QueryInfoRequest:
    """A QUERY_INFO request of any class (the library's structure refuses some classes)."""

    COMMAND = 0x0010  # SMB2 QUERY_INFO

    def __init__(self, file_id: bytes, kind: int, klass: int, limit: int, extra: int) -> None:
        self._data = struct.pack("<HBBIHHIII", 41, kind, klass, limit, 0, 0, 0, extra, 0) + file_id

    def pack(self) -> bytes:
        return self._data

    def __len__(self) -> int:
        return len(self._data)


class WireStatus(Exception):
    def __init__(self, status: int) -> None:
        super().__init__("the SMB server answered with an error status")
        self.status = status


class WireFailure(Exception):
    def __init__(self) -> None:
        super().__init__("the SMB request failed")


class Wire(Protocol):
    @property
    def max_read_size(self) -> int: ...

    def create(self, path: str, access: int, options: int) -> Created: ...

    def query_info(
        self, file_id: bytes, kind: int, klass: int, limit: int, extra: int = 0
    ) -> bytes: ...

    def query_directory(
        self, file_id: bytes, pattern: str, first: bool, limit: int
    ) -> bytes | None: ...

    def read(self, file_id: bytes, offset: int, length: int) -> bytes: ...

    def close(self, file_id: bytes) -> None: ...


class Connected(Wire, Protocol):
    """A wire with its connection: ``abort`` closes the socket from another thread (a running
    request then fails), ``release`` disconnects the tree, logs off and closes; neither raises."""

    def abort(self) -> None: ...

    def release(self) -> None: ...
