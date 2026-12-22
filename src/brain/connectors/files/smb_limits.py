"""The SMB transport's time limits and its end from another thread, without the library
(``docs/work/M04-20.md`` decision 5). ``smb_transport`` mixes these into the library's ``Tcp``
and ``Connection``.

- ``CONNECT_TIMEOUT_S`` bounds the connect and the negotiation together, ``REQUEST_TIMEOUT_S``
  session setup and tree connect together, and then each request.
- The library's own ``Connection.receive`` waits for ever without a ``timeout`` (its
  ``Session.connect`` gives none), and past it while a server keeps answering ``STATUS_PENDING``.
  :meth:`BoundedReceive.final` replaces that wait. Past the limit, or on ``abort`` (a cancelled
  call), the socket is ended, so nothing waits on this connection again.
- The one wait ``abort`` cannot cut short is the opening of the TCP connection, because the
  library holds that socket back until it is connected: it ends by its own limit, and the socket
  is then closed before anything is sent.
"""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any

from brain.connectors.files.smb_wire import WireFailure

CONNECT_TIMEOUT_S = 10
REQUEST_TIMEOUT_S = 60
POLL_S = 0.25  # how soon a wait notices that the receive thread has ended
STATUS_PENDING = 0x0000_0103
SHUT_RDWR = 2


class EndableSocket:
    _sock: Any  # the library's socket, None until it is connected

    def __init__(self) -> None:
        self._ending = threading.Lock()
        self._aborted = False

    @property
    def aborted(self) -> bool:
        with self._ending:
            return self._aborted

    def abort(self) -> None:
        """End the socket now, from any thread: a blocked send or receive on it returns. The
        library's ``close`` alone would wait for a blocked send."""
        with self._ending:
            self._aborted = True
            if self._sock is not None:
                with contextlib.suppress(OSError):
                    self._sock.shutdown(SHUT_RDWR)


class BoundedReceive:
    transport: Any
    outstanding_requests: dict[int, Any]
    _t_worker: Any  # the library's receive thread
    _aborted = False
    _until: float | None = None

    def _check_worker_running(self) -> None:
        raise NotImplementedError  # the library's, which comes first in the class order

    def limit(self, seconds: float | None) -> None:
        """From now on every response must have arrived within ``seconds`` from now, whatever each
        request's own limit; ``None`` lifts it."""
        self._until = None if seconds is None else time.monotonic() + seconds

    def final(self, request: Any, timeout: float | None) -> Any:
        """The response to ``request`` that is not ``STATUS_PENDING``."""
        until = time.monotonic() + (REQUEST_TIMEOUT_S if timeout is None else timeout)
        if self._until is not None:
            until = min(until, self._until)
        while self._answered(request, until):
            with request.response_event_lock:
                self._check_worker_running()
                response = request.response
                if response["status"].get_value() == STATUS_PENDING:
                    request.response_event.clear()
                    continue
            self.outstanding_requests.pop(request.message["message_id"].get_value(), None)
            return response
        self.abort()
        raise WireFailure

    def _answered(self, request: Any, until: float) -> bool:
        """Whether a response came before ``until``; False as soon as none can come any more."""
        while (left := until - time.monotonic()) > 0:
            if request.response_event.wait(min(left, POLL_S)):
                return True
            if not self._t_worker.is_alive():
                return bool(request.response_event.is_set())
        return False

    def abort(self) -> None:
        """End this connection's socket, now or as soon as there is one."""
        self._aborted = True
        transport = self.transport
        if transport is not None:
            transport.abort()

    def join(self) -> None:
        """Wait for the receive thread, whose socket has been closed."""
        worker = self._t_worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=REQUEST_TIMEOUT_S)
