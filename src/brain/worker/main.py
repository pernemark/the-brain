"""The worker process: settings, signals and exit codes (M04-12 criterion 5).

``main()`` reads ``Settings()``, installs handlers for SIGTERM and SIGINT on the running loop and
runs ``composition.run``. Exit codes (M04-12 decision 7):

- ``0``: a clean stop. The first signal sets the stop event: nothing new is leased, running jobs
  finish (log ``worker_stopping``, then ``worker_stopped``).
- ``1``: a second signal cancels the run: handlers are cancelled and their jobs stay ``running``
  until their lease expires (log ``worker_cancelled``); or any unexpected error (log
  ``worker_crashed`` with the exception's type name only).
- ``2``: a start-up refusal (log ``worker_startup_refused`` with its code), a settings error (the
  settings error text on stderr: the keys and fixed messages, never a value) or any argument (a
  fixed usage line on stderr).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from collections.abc import Sequence

from pydantic import ValidationError

from brain.config import Settings
from brain.worker import composition

logger = logging.getLogger(__name__)

USAGE = "usage: python -m brain.worker (takes no arguments; settings come from BRAIN_* variables)"
SIGNALS = (signal.SIGTERM, signal.SIGINT)
CLEAN, FAILED, REFUSED = 0, 1, 2


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _settings_error(error: ValidationError) -> str:
    """The keys and fixed messages of a settings error (``hide_input_in_errors``: no value)."""
    lines = [
        f"  {'.'.join(str(part) for part in entry['loc']) or '(settings)'}: {entry['msg']}"
        for entry in error.errors(include_url=False, include_input=False, include_context=False)
    ]
    return "\n".join(["worker: invalid settings", *lines])


def _log(event: str, **fields: object) -> None:
    level = logging.INFO if event in ("worker_stopping", "worker_stopped") else logging.ERROR
    logger.log(level, event, extra={"fields": fields})


async def serve(settings: Settings) -> int:
    """Run ``composition.run`` under the signal handlers; the exit code."""
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    task = asyncio.create_task(composition.run(settings, stop_event))
    signals: list[int] = []

    def on_signal(number: int) -> None:
        signals.append(number)
        if len(signals) == 1:
            _log("worker_stopping", signal=signal.Signals(number).name)
            stop_event.set()
        else:
            task.cancel()

    for number in SIGNALS:
        loop.add_signal_handler(number, on_signal, number)
    try:
        await task
    except asyncio.CancelledError:
        if len(signals) < 2:
            raise
        _log("worker_cancelled")
        return FAILED
    except composition.StartupRefused as refused:
        _log("worker_startup_refused", code=refused.code)
        return REFUSED
    except Exception as error:
        _log("worker_crashed", error_type=type(error).__name__)
        return FAILED
    finally:
        for number in SIGNALS:
            loop.remove_signal_handler(number)
    _log("worker_stopped")
    return CLEAN


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry of ``python -m brain.worker``; the exit code."""
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments:
        _say(USAGE)
        return REFUSED
    try:
        settings = Settings()
    except ValidationError as error:
        message = _settings_error(error)
    else:
        return asyncio.run(serve(settings))
    _say(message)
    return REFUSED
