"""SMB2 response bodies and information classes, parsed (pure; ``docs/work/M04-20.md``
decisions 6, 8 and 20; D11).

Every value here comes from the server, so every function checks each length and offset against
the bytes it was given and against the bound the request asked for, and returns ``None`` for
anything it cannot place: the caller treats that as a failure of the call (``BackendFailure``),
never as a smaller or default value. Offsets in SMB2 response bodies count from the start of the
64-byte SMB2 header (MS-SMB2 2.2.14, 2.2.34, 2.2.38, 2.2.20). Nothing here does I/O.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from brain.connectors.files import smb_names_policy

HEADER = 64
FILE_ID_BYTES = 16
_CREATE_BODY = 88
_OUTPUT_BODY = 8
_READ_BODY = 16
_DIRECTORY_ENTRY = 104


@dataclass(frozen=True)
class Basic:
    """``FileBasicInformation`` (MS-FSCC 2.4.7)."""

    last_write: int
    change: int
    attributes: int


@dataclass(frozen=True)
class Standard:
    """``FileStandardInformation`` (MS-FSCC 2.4.41)."""

    end_of_file: int
    links: int
    directory: bool


@dataclass(frozen=True)
class Created:
    """What a CREATE response says of the opened object (MS-SMB2 2.2.14)."""

    file_id: bytes
    last_write: int
    change: int
    end_of_file: int
    attributes: int


@dataclass(frozen=True)
class Listed:
    """One ``FileIdBothDirectoryInformation`` entry (MS-FSCC 2.4.17); ``name`` is ``None`` when
    its bytes do not decode."""

    name: str | None
    last_write: int
    change: int
    end_of_file: int
    attributes: int
    file_id: int


def created(body: bytes) -> Created | None:
    if len(body) < _CREATE_BODY or struct.unpack_from("<H", body, 0)[0] != 89:
        return None
    _, _, last_write, change, _, end_of_file, attributes = struct.unpack_from("<QQQQQQI", body, 8)
    file_id = body[64:80]
    return Created(file_id, last_write, change, end_of_file, attributes)


def output(body: bytes, limit: int) -> bytes | None:
    """The output buffer of a QUERY_INFO or QUERY_DIRECTORY response, at most ``limit`` bytes."""
    if len(body) < _OUTPUT_BODY or struct.unpack_from("<H", body, 0)[0] != 9:
        return None
    offset, length = struct.unpack_from("<HI", body, 2)
    if length == 0:
        return b""
    start = offset - HEADER
    if start < _OUTPUT_BODY or length > limit or start + length > len(body):
        return None
    return body[start : start + length]


def read_data(body: bytes, limit: int) -> bytes | None:
    """The data of a READ response, at most ``limit`` bytes."""
    if len(body) < _READ_BODY or struct.unpack_from("<H", body, 0)[0] != 17:
        return None
    offset = body[2]
    (length,) = struct.unpack_from("<I", body, 4)
    if length == 0:
        return b""
    start = offset - HEADER
    if start < _READ_BODY or length > limit or start + length > len(body):
        return None
    return body[start : start + length]


def basic(buffer: bytes) -> Basic | None:
    if len(buffer) != 40:
        return None
    _, _, last_write, change, attributes = struct.unpack_from("<QQQQI", buffer, 0)
    return Basic(last_write, change, attributes)


def standard(buffer: bytes) -> Standard | None:
    if len(buffer) != 24:
        return None
    _, end_of_file, links, _, directory = struct.unpack_from("<QQIBB", buffer, 0)
    return Standard(end_of_file, links, bool(directory))


def internal(buffer: bytes) -> int | None:
    """``FileInternalInformation``'s ``IndexNumber`` (MS-FSCC 2.4.22)."""
    if len(buffer) != 8:
        return None
    return int(struct.unpack_from("<Q", buffer, 0)[0])


def name(buffer: bytes) -> str | None:
    """``FileNameInformation`` or ``FileNormalizedNameInformation`` (MS-FSCC 2.4.28, 2.4.30)."""
    if len(buffer) < 4:
        return None
    (length,) = struct.unpack_from("<I", buffer, 0)
    if length != len(buffer) - 4:
        return None
    return smb_names_policy.decode(buffer[4:])


def volume_serial(buffer: bytes) -> int | None:
    """``FileFsVolumeInformation``'s ``VolumeSerialNumber`` (MS-FSCC 2.5.9)."""
    if len(buffer) < 18:
        return None
    _, serial, label = struct.unpack_from("<QII", buffer, 0)
    if 18 + label > len(buffer):
        return None
    return int(serial)


def _entry(buffer: bytes, offset: int, end: int) -> Listed | None:
    times = struct.unpack_from("<QQQQQQIII", buffer, offset + 8)
    _, _, last_write, change, end_of_file, _, attributes, name_length, _ = times
    (file_id,) = struct.unpack_from("<Q", buffer, offset + 96)
    start = offset + _DIRECTORY_ENTRY
    if start + name_length > end:
        return None
    raw = buffer[start : start + name_length]
    return Listed(
        smb_names_policy.decode(raw), last_write, change, end_of_file, attributes, file_id
    )


def directory(buffer: bytes, limit: int) -> tuple[Listed, ...] | None:
    """The entries of one ``FileIdBothDirectoryInformation`` page."""
    if not buffer or len(buffer) > limit:
        return None
    entries: list[Listed] = []
    offset = 0
    while True:
        if offset + _DIRECTORY_ENTRY > len(buffer):
            return None
        (following,) = struct.unpack_from("<I", buffer, offset)
        end = len(buffer) if following == 0 else offset + following
        if following and (following % 8 or following < _DIRECTORY_ENTRY or end > len(buffer)):
            return None
        entry = _entry(buffer, offset, end)
        if entry is None:
            return None
        entries.append(entry)
        if following == 0:
            return tuple(entries)
        offset = end
