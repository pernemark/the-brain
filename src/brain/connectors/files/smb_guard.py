"""The receive guard's frame loop, without the library (``docs/work/M04-20.md`` decisions 16
to 18). ``smb_transport.GuardedTcp`` puts it in front of the library's ``Tcp``.

:meth:`FrameGuard.recv` reads every frame itself: the length header first (``smb_frame_policy``,
before any buffer exists), then the frame, then the phase under its lock, and refuses what the
phase does not allow (fixed text, no frame bytes).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from brain.connectors.files import smb_frame_policy as frames


class GuardRefused(Exception):
    """A frame the receive guard refuses; the text is one of ``smb_frame_policy``'s."""


class FrameGuard:
    _recv: Callable[..., tuple[Any, Any]]  # the library's bounded socket read

    def __init__(self) -> None:
        self._phase = threading.Lock()
        self._strict: int | None = None
        self.kept: list[bytes] = []
        self.negotiate: bytes | None = None

    def switch_strict(self, session_id: int) -> None:
        with self._phase:
            self._strict = session_id

    def recv(self, timeout: int) -> bytes:
        header, timeout = self._recv(4, timeout)
        if not header:
            return b""
        length = frames.frame_length(header)
        if length is None:
            raise GuardRefused(frames.LENGTH)
        frame = self._recv(length, timeout)[0]
        if not frame:
            return b""
        with self._phase:
            refusal = self._classify(frame)
        if refusal is not None:
            raise GuardRefused(refusal)
        return bytes(frame)

    def _classify(self, frame: bytes) -> str | None:
        if self._strict is not None:
            return frames.strict_refusal(frame, self._strict)
        refusal = frames.setup_refusal(frame, len(self.kept), self.negotiate is not None)
        if refusal is None and frames.command(frame) == frames.NEGOTIATE:
            self.negotiate = frame
        elif refusal is None and frames.status(frame) == frames.STATUS_SUCCESS:
            self.kept.append(frame)
        return refusal
