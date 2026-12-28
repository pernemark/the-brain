"""The service for Office files (M07-16): ``python -m brain.extraction.office_service``.

``POST /extract`` takes one file as its body and its media type as ``Content-Type`` and gives one
answer in the form of ``docling_wire``; ``GET /healthz``; nothing else. It reads no setting but
where it listens (``BRAIN_HTTP_HOST``, ``BRAIN_HTTP_PORT``), no secret, and needs no database and no
store. It logs the size, the media type, the time and the outcome, never a name or a text.

It never parses a file itself: each goes to a fresh child (``docling_extractor.start_child``), as
the worker's did. One file at a time; a second waits ``WAIT_SECONDS`` and then gets ``503``. After
each child, what it left is ended and removed (``office_sweep``); what cannot be ends the service,
and the platform starts it again. It is therefore the first process of its container, and refuses to
start as anything else.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable, MutableMapping
from functools import partial
from typing import Any, Final

import uvicorn

import brain.core.h11_patterns  # noqa: F401
from brain.config import Settings
from brain.core.http_reads import LISTENER
from brain.core.log import configure
from brain.extraction import docling_wire as wire
from brain.extraction import office_sweep
from brain.extraction.docling_extractor import (
    CHILD_COMMAND,
    end_child,
    receive_answer,
    start_child,
)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]

WAIT_SECONDS: Final = 10.0
BODY_SECONDS: Final = 120.0
RUN_SECONDS: Final = 330.0
"""Over the worker's time-out, which decides: the worker leaves first, and its child is killed."""
SECOND_USER: Final = 65534
"""The user the child runs as when this process may change users."""
BACKLOG: Final = 64  # as ``brain.mcp`` (M13-37)

_log = logging.getLogger(__name__)


class _Refused(Exception):
    """No answer but this status."""

    def __init__(self, status: int, outcome: str) -> None:
        super().__init__(outcome)
        self.status = status
        self.outcome = outcome


class _Left(Exception):
    """The client went away: nobody reads an answer."""


def _header(scope: Scope, name: bytes) -> str | None:
    return next((v.decode("latin-1") for k, v in scope["headers"] if k == name), None)


async def _reply(send: Callable[..., Any], status: int, body: bytes = b"") -> None:
    headers = [(b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store")]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class OfficeService:
    """The ASGI app. ``sweep`` ends what a child left and says whether it could; ``end`` ends the
    process when it could not."""

    def __init__(
        self,
        sweep: Callable[[], bool],
        *,
        command: tuple[str, ...] = CHILD_COMMAND,
        user: int | None = None,
        end: Callable[[], object] | None = None,
        max_body: int = wire.MAX_BODY_BYTES,
        wait_seconds: float = WAIT_SECONDS,
        body_seconds: float = BODY_SECONDS,
        run_seconds: float = RUN_SECONDS,
    ) -> None:
        self._sweep = sweep
        self._command = command
        self._user = user
        self._end = partial(os._exit, 1) if end is None else end
        self._max_body = max_body
        self._wait_seconds = wait_seconds
        self._body_seconds = body_seconds
        self._run_seconds = run_seconds
        self._one = asyncio.Semaphore(1)

    async def __call__(
        self, scope: Scope, receive: Callable[..., Any], send: Callable[..., Any]
    ) -> None:
        if scope["type"] != "http":
            return
        path, method = scope["path"], scope["method"]
        if (method, path) == ("GET", wire.HEALTH_PATH):
            await _reply(send, 200)
        elif (method, path) != ("POST", wire.EXTRACT_PATH):
            await _reply(send, 404)
        else:
            await self._extract(scope, receive, send)

    async def _extract(
        self, scope: Scope, receive: Callable[..., Any], send: Callable[..., Any]
    ) -> None:
        started = time.monotonic()
        essence = _header(scope, b"content-type")
        size = 0

        def counted(more: int) -> None:
            nonlocal size
            size += more
            if size > self._max_body:
                raise _Refused(413, "over_bound")

        status, answer, outcome = 500, b"", "error"
        try:
            length = _header(scope, b"content-length")
            if length is not None and int(length) > self._max_body:
                raise _Refused(413, "over_bound")
            if essence not in wire.MEDIA_TYPES:
                essence = None  # what a client wrote goes into no record
                raise _Refused(415, "media_type")
            try:
                async with asyncio.timeout(self._wait_seconds):
                    await self._one.acquire()
            except TimeoutError:
                raise _Refused(503, "busy") from None
            try:
                answer, outcome = await self._file(essence, receive, counted)
                status = 200
            finally:
                self._one.release()
        except _Refused as refused:
            status, outcome = refused.status, refused.outcome
        except _Left:
            outcome = "client_left"
            return
        finally:
            fields = {
                "size": size,
                "media_type": essence,
                "seconds": round(time.monotonic() - started, 3),
                "outcome": outcome,
            }
            _log.info("office_extraction", extra={"fields": fields})
        await _reply(send, status, answer)

    async def _file(
        self, essence: str, receive: Callable[..., Any], counted: Callable[[int], None]
    ) -> tuple[bytes, str]:
        """The child's answer for the body; whatever ends it, nothing of the child is left."""
        child = await start_child(self._command, essence, self._user)
        answering = asyncio.ensure_future(receive_answer(child))
        watching: asyncio.Future[Any] | None = None
        try:
            try:
                async with asyncio.timeout(self._body_seconds):
                    assert child.stdin is not None
                    await self._feed(child.stdin, receive, counted)
            except TimeoutError:
                raise _Refused(408, "slow_body") from None
            watching = asyncio.ensure_future(receive())  # the next message says the client left
            done, _ = await asyncio.wait(
                {answering, watching}, timeout=self._run_seconds, return_when="FIRST_COMPLETED"
            )
            if watching in done:
                raise _Left
            if answering not in done:
                raise _Refused(wire.CHILD_FAILED_STATUS, "child_timeout")
            answer = answering.result()
            if answer is None:
                return wire.encode_failure("too_large"), "answer_over_bound"
            try:
                async with asyncio.timeout(self._run_seconds):
                    code = await child.wait()
            except TimeoutError:
                raise _Refused(wire.CHILD_FAILED_STATUS, "child_timeout") from None
            if code != 0:
                raise _Refused(wire.CHILD_FAILED_STATUS, "child_failed")
            return answer, "answered"
        finally:
            answering.cancel()
            if watching is not None:
                watching.cancel()
            try:
                await end_child(child)
            finally:
                if not self._sweep():
                    _log.error("office_extraction_processes_left")
                    self._end()

    async def _feed(
        self,
        stdin: asyncio.StreamWriter,
        receive: Callable[..., Any],
        counted: Callable[[int], None],
    ) -> None:
        """The body into the child's stdin as it comes, so this process never holds the file."""
        open_pipe = True
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                raise _Left
            chunk, more = message.get("body", b""), message.get("more_body", False)
            counted(len(chunk))
            if open_pipe and chunk:
                try:
                    stdin.write(chunk)
                    await stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    open_pipe = False  # the child ended first; its exit says how
        stdin.close()


def second_user() -> int | None:
    """:data:`SECOND_USER` if this process may start the child as it, without a new right."""
    if os.geteuid() != 0:
        return None

    async def probe() -> None:
        child = await start_child((sys.executable, "-I", "-c", ""), "", SECOND_USER)
        await end_child(child)

    try:
        asyncio.run(probe())
    except OSError:
        return None
    return SECOND_USER


def listen_address() -> tuple[str, int]:
    """The two settings it reads: where to listen."""
    host = os.environ.get("BRAIN_HTTP_HOST", "127.0.0.1")
    return host, int(os.environ.get("BRAIN_HTTP_PORT", "8000"))


def main(command: tuple[str, ...] = CHILD_COMMAND) -> None:
    """``command`` starts the child; a test gives a script that changes it first."""
    configure(Settings.model_construct())  # the defaults: it reads no setting for its log
    if not office_sweep.is_first_process():
        _log.error("office_extractor_must_be_the_first_process")
        raise SystemExit(2)
    user = second_user()
    users = {os.getuid()} if user is None else {os.getuid(), user}
    sweep = partial(office_sweep.sweep, users)
    if not sweep():  # a ``/tmp`` can outlive a restart
        _log.error("office_extraction_processes_left")
        raise SystemExit(1)
    host, port = listen_address()
    uvicorn.run(
        OfficeService(sweep, command=command, user=user),
        host=host,
        port=port,
        lifespan="off",
        log_config=None,
        access_log=False,
        proxy_headers=False,
        forwarded_allow_ips="",
        backlog=BACKLOG,
        **LISTENER,
    )


if __name__ == "__main__":
    main()
