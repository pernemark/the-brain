"""Entry point: ``python -m brain.operations.request_runner``, the process that carries out what an
operator asked for and that needs the rights of the purge (``docs/work/M13-22.md``;
``docs/developer-commands.md``, "The request runner").

It works through the queue with the loop that every such process has and the actions of
``brain.operations.runner_steps``. It takes no arguments and has no listener. It starts without a
bucket, a retention window, an index or a database: it looks for a request twice a minute, and
what an action needs is built when it is carried out.

**The end.** The first signal cancels what runs, which has :data:`STOP_SECONDS` to end and to write
that. Work that has not ended by then, a deletion on a hung volume for example, is left behind with
the process, and so is all of it at a second signal: the request is ``lost`` once its lease is over,
nobody takes it again, and the next purge goes on where this one was. The process then ends itself,
since closing the event loop would wait for the threads.

Exit codes: 0 a clean stop; 1 a stop that left work behind, or an error; 2 settings or arguments.
Records hold numbers, codes and class names, never a value.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from collections.abc import Sequence
from typing import Final, NoReturn

from pydantic import ValidationError

from brain.config import Settings
from brain.core import log as core_log
from brain.core import operator_request_process
from brain.core.engine_reasons import reason_of
from brain.core.operator_request_policy import RUNNER
from brain.core.operator_request_process import Own
from brain.operations import runner_steps

logger = logging.getLogger("brain.operations.request_runner")

USAGE: Final = (
    "usage: python -m brain.operations.request_runner (takes no arguments; settings come from "
    "BRAIN_* variables)"
)
SIGNALS: Final = (signal.SIGTERM, signal.SIGINT)
CLEAN, FAILED, REFUSED = 0, 1, 2
STOP_SECONDS: Final = 20.0
"""How long what runs has after a stop. The deployment kills the process ten seconds later."""


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _log(level: int, event: str, **fields: object) -> None:
    logger.log(level, event, extra={"fields": fields})


def _settings_error(error: ValidationError) -> str:
    """The keys and fixed messages of a settings error, never a value."""
    listed = error.errors(include_url=False, include_input=False, include_context=False)
    keys = [(".".join(map(str, entry["loc"])) or "(settings)", entry["msg"]) for entry in listed]
    lines = [f"  {key}: {text}" for key, text in keys]
    return "\n".join(["request_runner: invalid settings", *lines])


def _end_now() -> NoReturn:
    """The end of a process with work that has not ended. Its locks and connections go with it."""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(FAILED)


async def serve(settings: Settings) -> int:
    """Carry out requests until a signal; the exit code. It does not return when work is left."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    errors: list[str] = []

    def crashed(error: BaseException) -> None:
        errors.append(reason_of(error))
        stop.set()  # there is nothing else to do here: whoever started this starts it again

    own = Own(settings)
    task = asyncio.create_task(
        operator_request_process.run(
            own,
            RUNNER,
            stop,
            carry_out=runner_steps.carrying_out(own),
            stop_seconds=STOP_SECONDS,
            crashed=crashed,
        )
    )

    def on_signal(number: int) -> None:
        if stop.is_set():
            task.cancel()
            return
        _log(logging.INFO, "request_runner_stopping", signal=signal.Signals(number).name)
        stop.set()

    for number in SIGNALS:
        loop.add_signal_handler(number, on_signal, number)
    _log(logging.INFO, "request_runner_started")
    try:
        ended = await task
    except asyncio.CancelledError:
        ended = False
    except Exception as error:
        crashed(error)
    if errors:
        _log(logging.ERROR, "request_runner_crashed", error_type=errors[0])
        return FAILED
    if not ended:
        _log(logging.ERROR, "request_runner_left_work")
        _end_now()
    _log(logging.INFO, "request_runner_stopped")
    return CLEAN


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry; the exit code."""
    if sys.argv[1:] if argv is None else argv:
        _say(USAGE)
        return REFUSED
    try:
        settings = Settings()
    except ValidationError as error:
        _say(_settings_error(error))
        return REFUSED
    core_log.configure(settings)
    return asyncio.run(serve(settings))


if __name__ == "__main__":
    sys.exit(main())
