"""The receive guard's checks (pure; ``docs/work/M04-20.md`` decisions 17, 18 and 20).

``smb_transport.GuardedTcp`` reads bytes and calls these; it acts on no frame they refuse.

- :func:`frame_length`: the 4-byte Direct TCP header. The first byte must be 0 and the length at
  least 64 and at most :data:`FRAME_CAP` (1 MiB plus 64 KiB), checked before any buffer for the
  frame exists.
- :func:`setup_refusal`: until the session switches the transport to strict, a frame is an SMB2
  response (``\\xfeSMB``, ``SMB2_FLAGS_SERVER_TO_REDIR``, ``NextCommand`` 0) to ``NEGOTIATE`` or
  ``SESSION_SETUP``, only one of them to ``NEGOTIATE``, and only one ``SESSION_SETUP`` response
  with ``STATUS_SUCCESS``.
- :func:`strict_refusal`: afterwards, a frame is an SMB 3 transform (``\\xfdSMB``) of at least 116
  bytes with ``Flags`` 1, the session's id and an ``OriginalMessageSize`` of the frame less the
  52-byte transform header. Plaintext SMB2 (signed or not), compressed (``\\xfcSMB``) and any other
  protocol id are refused.
- :func:`session_flags_ok`: the final ``SESSION_SETUP`` response marks neither ``IS_GUEST`` nor
  ``IS_NULL``.
- :func:`plan_ok` and :func:`read_length`: a request (or compound) is sent only when its output
  bounds, plus 1 KiB per request, fit :data:`FRAME_CAP`; a ``READ`` asks for at most
  ``min(max_read_size, READ_CHUNK)``.

A refusal is one of the fixed texts below; none holds a byte of the frame.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence

FRAME_CAP = 1_114_112
READ_CHUNK = 1_048_576
REQUEST_SLACK = 1024
SMB2_HEADER = 64
TRANSFORM_HEADER = 52
MIN_STRICT = TRANSFORM_HEADER + SMB2_HEADER
SMB2 = b"\xfeSMB"
TRANSFORM = b"\xfdSMB"
SERVER_TO_REDIR = 0x0000_0001
SIGNED = 0x0000_0008
NEGOTIATE = 0x0000
SESSION_SETUP = 0x0001
STATUS_SUCCESS = 0x0000_0000
IS_GUEST = 0x0001
IS_NULL = 0x0002
TRANSFORM_ENCRYPTED = 0x0001

LENGTH = "the SMB frame length is refused"
SETUP = "the SMB frame is refused in the setup phase"
SECOND_SETUP = "a second successful SMB session setup response is refused"
STRICT = "the SMB frame is refused by the strict check"


def frame_length(header: bytes) -> int | None:
    """The frame length the Direct TCP header announces, or ``None`` when it is refused."""
    if len(header) != 4 or header[0] != 0:
        return None
    length = int.from_bytes(header[1:], "big")
    return length if SMB2_HEADER <= length <= FRAME_CAP else None


def command(frame: bytes) -> int:
    return int(struct.unpack_from("<H", frame, 12)[0])


def status(frame: bytes) -> int:
    return int(struct.unpack_from("<I", frame, 8)[0])


def flags(frame: bytes) -> int:
    return int(struct.unpack_from("<I", frame, 16)[0])


def setup_refusal(frame: bytes, successes: int, negotiated: bool) -> str | None:
    """Why a setup-phase frame is refused, or ``None``; ``successes`` is the number of successful
    ``SESSION_SETUP`` responses kept so far, ``negotiated`` whether a ``NEGOTIATE`` response was."""
    if len(frame) < SMB2_HEADER or frame[:4] != SMB2:
        return SETUP
    if not flags(frame) & SERVER_TO_REDIR or struct.unpack_from("<I", frame, 20)[0] != 0:
        return SETUP
    kind = command(frame)
    if kind not in (NEGOTIATE, SESSION_SETUP) or (kind == NEGOTIATE and negotiated):
        return SETUP
    if kind == SESSION_SETUP and status(frame) == STATUS_SUCCESS and successes:
        return SECOND_SETUP
    return None


def strict_refusal(frame: bytes, session_id: int) -> str | None:
    """Why a strict-phase frame is refused, or ``None``."""
    if len(frame) < MIN_STRICT or frame[:4] != TRANSFORM:
        return STRICT
    original, _, transform_flags, frame_session = struct.unpack_from("<IHHQ", frame, 36)
    if transform_flags != TRANSFORM_ENCRYPTED or frame_session != session_id:
        return STRICT
    if original != len(frame) - TRANSFORM_HEADER:
        return STRICT
    return None


def session_flags(frame: bytes) -> int | None:
    """The ``SessionFlags`` of a ``SESSION_SETUP`` response frame, or ``None``."""
    if len(frame) < SMB2_HEADER + 4 or command(frame) != SESSION_SETUP:
        return None
    if struct.unpack_from("<H", frame, SMB2_HEADER)[0] != 9:
        return None
    return int(struct.unpack_from("<H", frame, SMB2_HEADER + 2)[0])


def session_flags_ok(value: int | None) -> bool:
    return value is not None and not value & (IS_GUEST | IS_NULL)


def negotiate_time(frame: bytes) -> int | None:
    """The ``SystemTime`` (FILETIME) of a ``NEGOTIATE`` response frame, or ``None``."""
    if len(frame) < SMB2_HEADER + 48 or command(frame) != NEGOTIATE:
        return None
    if struct.unpack_from("<H", frame, SMB2_HEADER)[0] != 65:
        return None
    return int(struct.unpack_from("<Q", frame, SMB2_HEADER + 40)[0])


def plan_ok(outputs: Sequence[int]) -> bool:
    """Whether a request whose responses ask for ``outputs`` bytes each may be sent."""
    if not outputs or any(type(o) is not int or o < 0 for o in outputs):
        return False
    return sum(o + REQUEST_SLACK for o in outputs) <= FRAME_CAP


def read_length(max_read_size: int, wanted: int) -> int:
    """The length one ``READ`` asks for: at most ``wanted``, the server's maximum and
    :data:`READ_CHUNK`."""
    return max(0, min(wanted, max_read_size, READ_CHUNK))
