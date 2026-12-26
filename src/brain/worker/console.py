"""The operator console as a process: ``python -m brain.worker.console`` (``docs/work/M13-7.md``
decisions 6 to 9; ``docs/developer-commands.md``, "Operator console").

It serves the operator app with the console's page and API, and ``/metrics`` too: in a deployment
with a console it takes the place of ``python -m brain.operations``, with the same listener and
settings. The operator MCP server (``docs/work/M13-15.md``) is on a port of its own in the same
process, when ``BRAIN_OPERATOR_MCP_HTTP_PORT`` names one (``brain.worker.console_listeners``).

The process is here because only the composition root registers connector types and accepts an
operator's tokens. It leases no job and runs no scheduler; a task of the app carries out the
connection tests that a client asked for (``docs/work/M13-29.md``). A missing directory, database,
token file or identity does not stop the start: each request answers for that.

**The end.** A credential store on a hung volume keeps its thread, its transaction and the row lock
of its source; the lock must outlive the thread, or a file could appear after a removal. Closing
the event loop would cancel the store's task and then wait for ever for the default pool's threads.
So the loop is never closed: once ``serve()`` was called, :func:`_serve` ends the process itself.

1. The signals get uvicorn's own handler before ``serve()``, so one that comes before the ports are
   open is not lost, and the one uvicorn raises again at its end does nothing.
2. Both ports stop accepting. A request has :data:`REQUEST_SECONDS` to finish. One that has not is
   cancelled, which cancels a connection test and leaves a store that has begun alone. Then the
   lifespan ends, and with it the test of a client that is under way: its end is written while the
   pool is still open.
3. Tasks that still run get :data:`SETTLE_SECONDS`. Nothing is cancelled.
4. :meth:`_End.now` logs ``console_stopped``, flushes and calls ``os._exit``.

After an error, a listener that has ended by itself among them, step 2 is left out: no request gets
its time, the lifespan does not end, and the other port accepts until the process is gone.

:data:`STOP_SECONDS` after uvicorn began to stop, a timer thread ends the process, whatever still
waits, but not when the reader of the log hangs: it logs first, and blocks on that output too. Only
the supervisor's SIGKILL ends that one, so a deployment needs a stop time over ten seconds.

Exit codes: 0 an orderly stop, with a hung store too; 1 an error, the timer, or a listener that has
ended by itself; 2 a refused start. Texts and records hold keys, codes and class names, never a
value; one record holds the ports.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from typing import Final, NoReturn

import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError

import brain.core.h11_patterns  # noqa: F401
from brain.config import Settings
from brain.core.connector_api import registered_types
from brain.core.log import configure
from brain.core.operator_token import (
    OPERATOR_MCP_TOKEN_SECRET,
    OPERATOR_NAME,
    OperatorTokenAuthenticator,
)
from brain.operations.__main__ import server_options
from brain.operations.app import create_operator_app
from brain.operations.console_page import PageFileUnavailable
from brain.operations.operator_access import MCP_NAME, InvalidOperatorIdentities
from brain.worker import composition, console_listeners
from brain.worker.command_output import say, settings_error
from brain.worker.connectors import CONNECTORS
from brain.worker.console_listeners import ConsoleServer, ListenerRefused

logger = logging.getLogger(__name__)

CLEAN, FAILED, REFUSED = 0, 1, 2
SIGNALS: Final = (signal.SIGTERM, signal.SIGINT)
REQUEST_SECONDS: Final = 5
SETTLE_SECONDS: Final = 2.0
STOP_SECONDS: Final = 9.0

OPERATOR_IDENTITIES: Final = "operator_identities"
PAGE_FILE: Final = "page_file"
_TEXTS: Final[Mapping[str, str]] = {
    composition.FETCH_CA_FILE: "BRAIN_FETCH_CA_FILE does not name a readable CA bundle",
    composition.CONNECTOR_REGISTRATION: "a connector registration was refused",
    OPERATOR_IDENTITIES: "BRAIN_OPERATOR_IDENTITIES holds an invalid service name",
    PAGE_FILE: "a file of the console page cannot be read",
    console_listeners.CONSOLE: (
        "BRAIN_OPERATOR_HTTP_HOST and BRAIN_OPERATOR_HTTP_PORT cannot be listened on"
    ),
    console_listeners.MCP: (
        "BRAIN_OPERATOR_HTTP_HOST and BRAIN_OPERATOR_MCP_HTTP_PORT cannot be listened on"
    ),
}
USAGE: Final = (
    "usage: python -m brain.worker.console (takes no arguments; settings come from BRAIN_* "
    "variables)"
)


def _refused(code: str) -> int:
    logger.error("console_startup_refused", extra={"fields": {"code": code}})
    say(f"console: {_TEXTS[code]}")
    return REFUSED


def _crashed(error_type: str) -> int:
    logger.error("console_crashed", extra={"fields": {"error_type": error_type}})
    return FAILED


class _End:
    """The one way out of the process once ``serve()`` was called. Two threads may come here."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._waiting = asyncio.current_task()
        self._begun = threading.Lock()

    def running(self) -> set[asyncio.Task[object]]:
        """The tasks that have not ended, without the one that waits for them."""
        return {task for task in asyncio.all_tasks(self._loop) if task is not self._waiting}

    def now(self, code: int) -> NoReturn:
        """The last record, then the end, with the event loop still open: a task that waits for a
        hung store keeps its transaction until the process is gone. The second thread that comes
        here writes nothing and ends the process. It is no way out when a reader of the output
        hangs: :meth:`late` logs before it comes here, and blocks on the same output."""
        try:
            if self._begun.acquire(blocking=False):
                left = len(self.running())
                level = logging.WARNING if left else logging.INFO
                fields = {"exit_code": code, "tasks": left}
                logger.log(level, "console_stopped", extra={"fields": fields})
                sys.stdout.flush()
                sys.stderr.flush()
        finally:
            os._exit(code)

    def late(self) -> NoReturn:
        self.now(_crashed("StopTimeout"))

    def begun(self) -> None:
        """The server begins to stop: from here the end has its limit."""
        timer = threading.Timer(STOP_SECONDS, self.late)
        timer.daemon = True
        timer.start()


async def _settle(end: _End) -> None:
    """Wait for the tasks that still run, and for those they start, as long as there is time."""
    loop = asyncio.get_running_loop()
    until = loop.time() + SETTLE_SECONDS
    while (running := end.running()) and (left := until - loop.time()) > 0:
        await asyncio.wait(running, timeout=left)


async def _outcome(server: ConsoleServer) -> int:
    """Serve until a signal; the exit code."""
    try:
        for number in SIGNALS:
            signal.signal(number, server.handle_exit)
        await server.serve()
        # uvicorn returns as usual when the app's lifespan fails at its end, and only notes it here.
        return _crashed("LifespanFailed") if server.lifespan.should_exit else CLEAN
    except ListenerRefused as refused:
        return _refused(refused.code)
    except SystemExit:  # uvicorn's answer when the app does not start
        return _crashed("LifespanFailed")
    except BaseException as error:
        return _crashed(type(error).__name__)


async def _serve(console: uvicorn.Config, mcp: uvicorn.Config | None) -> NoReturn:
    """:func:`_outcome`, then the end of the process, whatever happened. It never returns, so
    ``asyncio.run`` never closes the loop."""
    end = _End()
    code = FAILED
    try:
        code = await _outcome(ConsoleServer(console, mcp, end.begun))
        await _settle(end)
    finally:
        end.now(code)


def build(settings: Settings, connectors: composition.Entries) -> FastAPI:
    """The app. The types it shows are those of the registry that a connection test asks. It has
    one authenticator for the page and one for the operator MCP server, each with a token file and
    a name of its own; each warns once per state of its file and not once per request.

    The MCP server is there only when a port is named for it: an installation from before that
    setting has none after an upgrade, so one that lists its identity is told."""
    composition.connector_checks(settings, connectors)
    if OPERATOR_NAME not in settings.operator_identities:
        logger.warning("console has no operator")
    mcp = None
    if settings.operator_mcp_http_port is not None:
        mcp = OperatorTokenAuthenticator(settings, secret=OPERATOR_MCP_TOKEN_SECRET, name=MCP_NAME)
    elif MCP_NAME in settings.operator_identities:
        logger.warning("no operator MCP server: BRAIN_OPERATOR_MCP_HTTP_PORT is not set")
    return create_operator_app(
        settings,
        authenticator=OperatorTokenAuthenticator(settings),
        mcp_authenticator=mcp,
        connector_types=registered_types(),
    )


def configs(app: FastAPI, settings: Settings) -> tuple[uvicorn.Config, uvicorn.Config | None]:
    """What each port serves of the one ``app``, and how."""
    options = server_options(settings)
    port = settings.operator_mcp_http_port
    return (
        uvicorn.Config(
            console_listeners.without_mcp(app),
            **options,
            timeout_graceful_shutdown=REQUEST_SECONDS,
        ),
        None if port is None else console_listeners.mcp_config(app, port, options),
    )


def main(argv: Sequence[str] | None = None, *, connectors: composition.Entries = CONNECTORS) -> int:
    """The process entry: the exit code of a refused start; otherwise it does not return.
    ``connectors`` are the types to register."""
    if sys.argv[1:] if argv is None else argv:
        say(USAGE)
        return REFUSED
    try:
        settings = Settings()
    except ValidationError as error:
        say(settings_error("console", error))
        return REFUSED
    configure(settings)
    try:
        app = build(settings, connectors)
    except composition.StartupRefused as refused:
        return _refused(refused.code)
    except InvalidOperatorIdentities:
        return _refused(OPERATOR_IDENTITIES)
    except PageFileUnavailable:
        return _refused(PAGE_FILE)
    except Exception as error:
        return _crashed(type(error).__name__)
    asyncio.run(_serve(*configs(app, settings)))


if __name__ == "__main__":
    sys.exit(main())
