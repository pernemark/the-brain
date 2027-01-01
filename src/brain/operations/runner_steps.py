"""What the request runner carries out for an operator who asked for it: ``count_purge``, ``purge``,
``count_revisions``, ``remove_revisions``, ``check_content_store``, ``repair_content_store`` and
``ensure_bucket`` (``docs/work/M13-22.md`` decision 2). They are the functions of the commands of
``brain.operations.purge``, ``brain.operations.revisions``, ``brain.core.content_check`` and
``brain.core.s3_content_store``, with the same window, limits and lock. Nothing here decides what
is deleted.

The core's loop has looked twice before anything here runs: whether a person confirmed the request,
and whether that person may still act. Two things are held here as well:

- **A purge removes by the window that a person was shown.** The last count before the confirmation
  says which one it was. Without such a count, or with another window in this process now, nothing
  is removed.
- **The two options of a repair are the step's own.** Neither has a default.

What an action needs is built when it is carried out, so the runner starts without a bucket, a
window or an index. A request has :data:`LIMIT_SECONDS`, as the scheduled purge has; then it is
cancelled as at a stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final
from uuid import UUID

from brain.core import content_check, content_check_calc
from brain.core.content_check import LimitReached
from brain.core.content_store import ContentStoreUnavailable
from brain.core.operator_request_loop import CarryOut
from brain.core.operator_request_process import Own, connected
from brain.core.operator_request_reads import last_done
from brain.core.operator_request_steps_policy import (
    DONE,
    FAILED,
    STOPPED,
    UNAVAILABLE,
    UNKNOWN,
    Report,
    Steps,
)
from brain.core.operator_requests import Request
from brain.core.s3_content_store import S3ContentStore
from brain.operations import purge, revisions_calc, revisions_run

LIMIT_SECONDS: Final = 4 * 3600.0
"""How long one request may take."""
AGAIN_SECONDS: Final = 30.0
"""How long work that was cancelled for its time has to end before it is cancelled again."""
SHOWN_STOPS: Final = 50

NOT_COUNTED: Final = "not_counted"
WINDOW_CHANGED: Final = "window_changed"
REFUSED: Final = "refused"
INCOMPLETE: Final = "incomplete"
_REFUSALS: Final[Mapping[str, str]] = {
    content_check_calc.MISSING_REFUSAL: "too_many_missing",
    content_check_calc.UNKNOWN_REFUSAL: "too_many_unknown",
}

NOT_CONFIRMED: Final = "not_confirmed"
# A name that is not there any more is `invalid`, and `changed` is said of settings elsewhere; the
# others are codes of their own.
_REVISION_CODES: Final[Mapping[str, str]] = {
    revisions_run.UNKNOWN_SOURCE: "invalid",
    revisions_run.UNKNOWN_ITEM: "invalid",
    revisions_calc.UNKNOWN_REVISION: "invalid",
    revisions_calc.CHANGED: "list_changed",
}
Outcome = tuple[str | None, Report | None]
"""The code of a step that failed, None for one that is done, and its report."""
Sleep = Callable[[float], Awaitable[object]]


async def _count_purge(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    window = own.settings.purge_retention_seconds
    found = await purge.execute(own.settings, dry_run=True)
    return None, {"window_seconds": window, "due": found.totals}


def _window_of(count: Request | None) -> int | None:
    """The window that a count was made with; None when that is not known."""
    match None if count is None else count.result:
        case {"steps": [{"report": {"window_seconds": int(window)}}]}:
            return window
        case _:
            return None


async def _purge(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    window = own.settings.purge_retention_seconds
    if window is None:
        raise purge.Refused(purge.NO_POLICY)
    if request.decided_at is None:  # the loop has looked: a person has confirmed it
        return NOT_COUNTED, None
    async with connected(own) as conn:
        counted = _window_of(await last_done(conn, "count_purge", request.decided_at))
    if counted is None:
        return NOT_COUNTED, None
    if counted != window:
        return WINDOW_CHANGED, None
    done = await purge.execute(own.settings, dry_run=False)
    stopped = [problem.fields() for problem in done.problems]
    return INCOMPLETE if stopped else None, {
        "window_seconds": window,
        "totals": done.totals,
        "stopped": stopped[:SHOWN_STOPS],
        "stopped_more": len(stopped[SHOWN_STOPS:]),
    }


async def _count_revisions(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    found = await revisions_run.count(own.settings, UUID(step["source"]), step["item"])
    return None, found.report()


async def _remove_revisions(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    if request.decided_at is None or request.decided_by is None:  # no person has confirmed it
        return NOT_CONFIRMED, None
    named = step["revisions"]
    done = await revisions_run.remove(
        own.settings,
        UUID(step["source"]),
        step["item"],
        None if named is None else [UUID(each) for each in named],
        step["expected_digest"],
        operator=request.decided_by,
    )
    return INCOMPLETE if done.unfinished else None, done.report()


def _shown(found: content_check.Report) -> Report:
    refused = [_REFUSALS[reason] for reason in found.refused]
    return {"counts": found.counts.shown(), "refused": refused}


async def _check_content_store(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    """Done when it was counted: that a repair would be refused is its answer."""
    found = await content_check.execute(
        own.settings, dry_run=True, allow_missing=False, allow_unknown=False
    )
    return None, _shown(found)


async def _repair_content_store(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    try:
        found = await content_check.execute(
            own.settings,
            dry_run=False,
            allow_missing=step["allow_missing"],
            allow_unknown=step["allow_unknown"],
        )
    except LimitReached:
        return INCOMPLETE, None
    return REFUSED if found.refused else None, _shown(found)


def _no_connection() -> Any:
    raise ContentStoreUnavailable  # the making of the bucket writes nothing in the database


async def _ensure_bucket(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    store = await own.files.run(lambda: S3ContentStore(own.settings, _no_connection))
    await store.ensure_bucket()
    return None, None


Action = Callable[[Own, Request, Mapping[str, Any]], Awaitable[Outcome]]
ACTIONS: Final[Mapping[str, Action]] = {
    "count_purge": _count_purge,
    "purge": _purge,
    "count_revisions": _count_revisions,
    "remove_revisions": _remove_revisions,
    "check_content_store": _check_content_store,
    "repair_content_store": _repair_content_store,
    "ensure_bucket": _ensure_bucket,
}


async def _in_order(own: Own, request: Request, ended: Steps) -> str | None:
    """The steps in order; the first that is not done ends the request."""
    for step in request.steps:
        try:
            code, report = await ACTIONS[step["action"]](own, request, step)
        except revisions_calc.Refused as refused:
            code, report = _REVISION_CODES.get(refused.code, refused.code), None
        except purge.Refused as refused:
            code, report = purge.CODES[str(refused)], None
        except ContentStoreUnavailable:
            ended(UNKNOWN, UNAVAILABLE)
            return UNAVAILABLE
        ended(DONE if code is None else FAILED, code, report)
        if code is not None:
            return code
    return None


def carrying_out(own: Own, *, sleep: Sleep = asyncio.sleep) -> CarryOut:
    """The steps, for :data:`LIMIT_SECONDS` at most. ``sleep``: a test moves the time."""

    async def carry_out(request: Request, ended: Steps) -> str | None:
        work = asyncio.current_task()
        assert work is not None  # the loop's
        over = False

        async def limit() -> None:
            nonlocal over
            await sleep(LIMIT_SECONDS)
            over = True
            while True:  # as the loop does it: work can lose a cancellation
                work.cancel()
                await sleep(AGAIN_SECONDS)

        timer = asyncio.create_task(limit())
        try:
            return await _in_order(own, request, ended)
        except (asyncio.CancelledError, Exception):
            if not over:
                raise
        finally:
            timer.cancel()
        ended(UNKNOWN, STOPPED)
        return STOPPED

    return carry_out
