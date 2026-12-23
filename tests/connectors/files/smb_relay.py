"""A loopback relay between the SMB transport and the stand-in (``docs/work/M04-20.md``
criteria 16 to 18).

The relay listens on an ephemeral port on ``127.0.0.1`` and forwards Direct TCP frames both ways.
It keeps every frame the client sent (``client``) and every server frame it saw (``server``), each
without its 4-byte header. A test sets :attr:`Relay.edit` to change the server's stream: it is
called with each server frame's position and bytes and returns the raw bytes to send in its place
(``None`` to pass it on unchanged; any bytes, header included, may be returned, so lengths and
injected frames are the test's own). :attr:`Relay.before_server` is called with the next server
frame's position before it is read, so a frame can be injected ahead of the server's answer.
Everything sent is synthetic or the stand-in's own traffic.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Callable
from types import TracebackType

Edit = Callable[[int, bytes], bytes | None]
Inject = Callable[[int], bytes | None]


def _read_exact(sock: socket.socket, size: int) -> bytes | None:
    data = b""
    while len(data) < size:
        try:
            chunk = sock.recv(size - len(data))
        except OSError:
            return None
        if not chunk:
            return None
        data += chunk
    return data


def _frame(sock: socket.socket) -> bytes | None:
    header = _read_exact(sock, 4)
    if header is None:
        return None
    return _read_exact(sock, int.from_bytes(header[1:], "big"))


def framed(frame: bytes) -> bytes:
    return b"\x00" + len(frame).to_bytes(3, "big") + frame


class Relay:
    def __init__(self, host: str, port: int) -> None:
        self.target = (host, port)
        self.connect = socket.create_connection
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.listener.getsockname()[1])
        self.client: list[bytes] = []
        self.server: list[bytes] = []
        self.edit: Edit | None = None
        self.before_server: Inject | None = None
        self.lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._sockets: list[socket.socket] = []
        self._closed = False
        self._accept = threading.Thread(target=self._serve, name="smb-relay", daemon=True)
        self._accept.start()

    def __enter__(self) -> Relay:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        with contextlib.suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)  # wakes ``accept``
        self.listener.close()
        for sock in list(self._sockets):
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        for thread in [self._accept, *self._threads]:
            thread.join(timeout=10)

    def owned(self) -> int:
        """The relay's own share of ``smb_support.handles()``: its open sockets (the listener
        included) and its live threads."""
        sockets = [self.listener, *self._sockets]
        threads = [self._accept, *self._threads]
        return sum(1 for s in sockets if s.fileno() != -1) + 1000 * sum(
            1 for t in threads if t.is_alive()
        )

    def _serve(self) -> None:
        while not self._closed:
            try:
                accepted, _ = self.listener.accept()
            except OSError:
                return
            upstream = self.connect(self.target)
            self._sockets += [accepted, upstream]
            for target in (self._upward, self._downward):
                thread = threading.Thread(
                    target=target, args=(accepted, upstream), name="smb-relay", daemon=True
                )
                self._threads.append(thread)
                thread.start()

    def _upward(self, client: socket.socket, upstream: socket.socket) -> None:
        while True:
            frame = _frame(client)
            if frame is None:
                break
            with self.lock:
                self.client.append(frame)
            try:
                upstream.sendall(framed(frame))
            except OSError:
                break
        self._shut(upstream)

    def _downward(self, client: socket.socket, upstream: socket.socket) -> None:
        position = 0
        while True:
            injected = None if self.before_server is None else self.before_server(position)
            if injected is not None:
                if not self._send(client, injected):
                    break
                continue
            frame = _frame(upstream)
            if frame is None:
                break
            with self.lock:
                self.server.append(frame)
            replaced = None if self.edit is None else self.edit(position, frame)
            position += 1
            if not self._send(client, framed(frame) if replaced is None else replaced):
                break
        self._shut(client)

    @staticmethod
    def _send(sock: socket.socket, data: bytes) -> bool:
        try:
            sock.sendall(data)
        except OSError:
            return False
        return True

    @staticmethod
    def _shut(sock: socket.socket) -> None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
