"""NT status codes to backend errors (pure; ``docs/work/M04-20.md`` decision 8).

- ``STATUS_ACCESS_DENIED`` is :class:`Unreadable`;
- ``STATUS_BUFFER_OVERFLOW`` and ``STATUS_BUFFER_TOO_SMALL`` are :class:`TooLarge`;
- the not-found, not-a-directory, is-a-directory, stopped-on-symlink, delete-pending,
  invalid-name and deleted statuses are :class:`Vanished`;
- anything else is :class:`BackendFailure`.
"""

from __future__ import annotations

from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    TooLarge,
    Unreadable,
    Vanished,
)

ACCESS_DENIED = 0xC000_0022
BUFFER_OVERFLOW = 0x8000_0005
BUFFER_TOO_SMALL = 0xC000_0023
OBJECT_NAME_NOT_FOUND = 0xC000_0034
OBJECT_PATH_NOT_FOUND = 0xC000_003A
NOT_A_DIRECTORY = 0xC000_0103
FILE_IS_A_DIRECTORY = 0xC000_00BA
STOPPED_ON_SYMLINK = 0x8000_002D
DELETE_PENDING = 0xC000_0056
OBJECT_NAME_INVALID = 0xC000_0033
FILE_DELETED = 0xC000_0123
END_OF_FILE = 0xC000_0011
INVALID_INFO_CLASS = 0xC000_0003
NOT_SUPPORTED = 0xC000_00BB
INVALID_PARAMETER = 0xC000_000D

VANISHED = frozenset(
    {
        OBJECT_NAME_NOT_FOUND,
        OBJECT_PATH_NOT_FOUND,
        NOT_A_DIRECTORY,
        FILE_IS_A_DIRECTORY,
        STOPPED_ON_SYMLINK,
        DELETE_PENDING,
        OBJECT_NAME_INVALID,
        FILE_DELETED,
    }
)
TOO_LARGE = frozenset({BUFFER_OVERFLOW, BUFFER_TOO_SMALL})
# The handle-name class is not offered: ask for ``FileNameInformation`` instead.
NAME_CLASS_REFUSED = frozenset({INVALID_INFO_CLASS, NOT_SUPPORTED, INVALID_PARAMETER})


def error(status: int) -> BackendError:
    if status == ACCESS_DENIED:
        return Unreadable()
    if status in TOO_LARGE:
        return TooLarge()
    if status in VANISHED:
        return Vanished()
    return BackendFailure()
