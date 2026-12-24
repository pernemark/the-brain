"""A scripted SMB server for trees too large for the stand-in (``docs/work/M04-28.md`` criterion
1): every path is a directory or a file as it is asked for, its id follows from the order of the
first opens, and every descriptor is one of the largest, or as long as ``sizes`` says for its
path, new bytes for each answer. Nothing here reaches a socket.
"""

from __future__ import annotations

import struct
from collections.abc import Callable

from brain.connectors.files import smb_wire as w
from brain.connectors.files.smb_info_calc import Created

TIME = 133_000_000_000_000_000
DIRECTORY, NORMAL = 0x10, 0x80


class ScriptedWire:
    """``described`` counts the directory descriptors given; ``before_open`` runs before each
    CREATE, so after everything the backend did with the answers before it."""

    max_read_size = 65_536

    def __init__(self) -> None:
        self.described = 0
        self.opened = 0
        self.sizes: dict[str, int] = {}
        self.before_open: Callable[[], None] | None = None
        self._ids: dict[str, int] = {}
        self._open: dict[bytes, tuple[str, bool]] = {}

    def create(self, path: str, access: int, options: int) -> Created:
        if self.before_open is not None:
            self.before_open()
        self.opened += 1
        self._ids.setdefault(path, len(self._ids) + 1)
        handle = self.opened.to_bytes(16, "big")
        directory = bool(options & w.FILE_DIRECTORY_FILE)
        self._open[handle] = (path, directory)
        return Created(handle, TIME, TIME, 0, DIRECTORY if directory else NORMAL)

    def id_of(self, path: str) -> int:
        """The id of ``path``, given now if it was not opened yet."""
        return self._ids.setdefault(path, len(self._ids) + 1)

    def query_info(
        self, file_id: bytes, kind: int, klass: int, limit: int, extra: int = 0
    ) -> bytes:
        path, directory = self._open[file_id]
        if kind == w.INFO_SECURITY:
            self.described += directory
            return bytes(self.sizes.get(path, w.DESCRIPTOR_LIMIT))
        if kind == w.INFO_FILESYSTEM:
            return struct.pack("<QIIH", TIME, 7, 0, 0)
        if klass == w.FILE_BASIC:
            attributes = DIRECTORY if directory else NORMAL
            return struct.pack("<QQQQII", TIME, TIME, TIME, TIME, attributes, 0)
        if klass == w.FILE_INTERNAL:
            return struct.pack("<Q", self._ids[path])
        if klass == w.FILE_STANDARD:
            return struct.pack("<QQIBBH", 0, 0, 1, 0, directory, 0)
        name = f"\\{path}".encode("utf-16-le")
        return struct.pack("<I", len(name)) + name

    def query_directory(
        self, file_id: bytes, pattern: str, first: bool, limit: int
    ) -> bytes | None:
        raise AssertionError("no listing is scripted")

    def read(self, file_id: bytes, offset: int, length: int) -> bytes:
        raise AssertionError("no content is scripted")

    def close(self, file_id: bytes) -> None:
        del self._open[file_id]

    def abort(self) -> None:
        pass

    def release(self) -> None:
        pass
