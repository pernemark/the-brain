"""Synthetic SMB2 frames for the receive-guard tests (MS-SMB2 2.2.1.2, 2.2.41, 2.2.6, 2.2.4)."""

from __future__ import annotations

import struct

SMB2 = b"\xfeSMB"
TRANSFORM = b"\xfdSMB"
COMPRESSED = b"\xfcSMB"
NEGOTIATE = 0x0000
SESSION_SETUP = 0x0001
TREE_CONNECT = 0x0003
CREATE = 0x0005
QUERY_DIRECTORY = 0x000E
SERVER_TO_REDIR = 0x1
SIGNED = 0x8
MORE_PROCESSING = 0xC0000016
SESSION = 0x0000_1234_5678_9ABC


def header(
    command: int,
    *,
    status: int = 0,
    flags: int = SERVER_TO_REDIR,
    next_command: int = 0,
    message_id: int = 1,
    session_id: int = SESSION,
    protocol: bytes = SMB2,
    reserved: int = 0,
) -> bytes:
    return (
        protocol
        + struct.pack(
            "<HHIHHIIQIIQ",
            64,
            1,
            status,
            command,
            1,
            flags,
            next_command,
            message_id,
            reserved,
            0,
            session_id,
        )
        + b"\x00" * 16
    )


def session_setup_response(
    session_flags: int, *, status: int = 0, flags: int = SERVER_TO_REDIR
) -> bytes:
    body = struct.pack("<HHHH", 9, session_flags, 72, 0)
    return header(SESSION_SETUP, status=status, flags=flags) + body


def negotiate_response(system_time: int = 133_000_000_000_000_000) -> bytes:
    body = (
        struct.pack("<HHHH", 65, 1, 0x0311, 0)
        + b"\x00" * 16
        + struct.pack("<IIIIQQHHI", 0, 1 << 20, 1 << 20, 1 << 20, system_time, 0, 128, 0, 0)
    )
    return header(NEGOTIATE) + body


def transform(
    inner_length: int = 80,
    *,
    session_id: int = SESSION,
    flags: int = 1,
    original: int | None = None,
    protocol: bytes = TRANSFORM,
) -> bytes:
    size = inner_length if original is None else original
    return (
        protocol
        + b"\x11" * 16
        + b"\x22" * 16
        + struct.pack("<IHHQ", size, 0, flags, session_id)
        + b"\x33" * inner_length
    )


def framed(frame: bytes) -> bytes:
    """``frame`` with its Direct TCP header."""
    return b"\x00" + len(frame).to_bytes(3, "big") + frame
