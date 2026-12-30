"""The one way a read operation reads as its caller (spec 5 "Read API", D4, D5, D13).

:func:`read_in_run` authenticates the request (``run_identity.authenticate_run``, no connection
borrowed), then borrows one connection, opens one snapshot (``brain.api.snapshot``), builds the
:class:`RunContext` in it (``run_identity.scope_in``) and calls the operation's ``read`` with a
:class:`RunSnapshot` on that same connection. Identity, entitlement, scope and every read of the
operation come from one ``REPEATABLE READ READ ONLY`` snapshot; the snapshot ends and the connection
goes back to the pool before :func:`read_in_run` returns, so a route builds its whole answer from
what ``read`` returned. A route may give an ``admission`` around the borrow and the read; it is
given the caller that signed in (``search`` and ``read``: ``brain.api.hold_bound``; ``related``:
``brain.api.walk_turns``).

Answers. The refusals of ``authenticate_run`` (429, 401, 400, 503) come first; then 403 for an
unknown or disabled service identity; any other failure in the run (borrowing the connection, the
snapshot, the scope, ``read`` itself, an ``HTTPException`` raised by ``read`` included) is 503 with
fixed text and no context, and is logged by class name only. So is a run that goes over its hold
bound (``BRAIN_API_RUN_TIMEOUT_SECONDS``: ``TimeoutError`` or ``QueryCanceled``), which is also
counted; it ends at most two seconds after it, also on a frozen path (``brain.core.run_bound``).
A run that ends early never answers with a part of its result. An operation may leave out what an
engine could not give, when the answer says so (``search``, M08-23); :meth:`RunSnapshot.share_ends`
gives it the time for that. Nothing of the run (caller, subject, scope, connection) is kept once it
returns.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from typing import Final

from fastapi import HTTPException, Request, Response

from brain.api.refusals import NO_STORE, refusal
from brain.api.run_identity import (
    SCOPE_REFUSALS,
    RunContext,
    RunIdentityConfig,
    authenticate_run,
    client_of,
    run_timed_out,
    scope_in,
)
from brain.api.snapshot import Connection, snapshot, timeout_ms
from brain.core.identity import Caller
from brain.core.run_bound import run_bound
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness

_log = logging.getLogger("brain.api.run_reads")
_NO_CONFIG: Final = "NoRunConfiguration"


@dataclass(frozen=True)
class ReadSettings:
    """What every decision of a read needs besides the run: one of each per app.

    The decision cache is keyed on the principals, the scope, the evidence and the freshness
    window, so requests may share it."""

    freshness: Freshness
    cache: DecisionCache

    def __repr__(self) -> str:
        return "<ReadSettings>"


@dataclass(frozen=True)
class RunSnapshot:
    """One run's connection, inside its snapshot, with its context, read settings and hold bound:
    when it began, in the event loop's clock, and its seconds."""

    conn: Connection
    context: RunContext
    freshness: Freshness
    cache: DecisionCache
    began: float
    bound: float

    def share_ends(self, share: float) -> float:
        """When ``share`` of the hold bound is over, in the event loop's clock. It counts from
        where the bound does, so a slow borrow of the connection is taken from it."""
        return self.began + share * self.bound

    def __repr__(self) -> str:
        return "<RunSnapshot>"


def _unavailable(error: str) -> HTTPException:
    # The class name only: an exception's text can carry an identity, a principal or a row.
    _log.warning("run read unavailable", extra={"fields": {"error": error}})
    return refusal(503)


def _configured(request: Request) -> tuple[RunIdentityConfig, ReadSettings] | None:
    state = request.app.state
    config = getattr(state, "run_identity", None)
    settings = getattr(state, "run_reads", None)
    if type(config) is not RunIdentityConfig or type(settings) is not ReadSettings:
        return None
    return config, settings


async def read_in_run[T](
    request: Request,
    response: Response,
    read: Callable[[RunSnapshot], Awaitable[T]],
    *,
    admission: Callable[[Caller], AbstractAsyncContextManager[None]] | None = None,
) -> T:
    """``read`` on one connection in one snapshot as the request's caller, or a fixed refusal.

    ``admission``, when given, is called with the authenticated caller. What it gives is entered
    after authentication and the rate limit, before the connection is borrowed, and left after the
    connection is given back, for an answer and for an error alike; its failure to enter is the
    run's 503. The hold bound starts once it is entered."""
    configured = _configured(request)
    if configured is None:
        raise _unavailable(_NO_CONFIG) from None
    config, settings = configured
    response.headers["Cache-Control"] = NO_STORE
    headers = request.headers
    run = await authenticate_run(
        config,
        headers.getlist("authorization"),
        headers.getlist("x-brain-sources"),
        client=client_of(request, config),
    )
    refused: int | None = None
    error = ""
    try:
        async with nullcontext() if admission is None else admission(run.caller):
            began = asyncio.get_running_loop().time()
            # The hold bound (M12-10 decision 7): the borrow, the snapshot, the scope and the read,
            # on the client side, the ending after them too (M12-56); every statement in the
            # snapshot on the server side as well.
            async with (
                run_bound(config.run_timeout),
                config.connections() as conn,
                snapshot(conn, statement_timeout_ms=timeout_ms(config.run_timeout)),
            ):
                try:
                    context = await scope_in(conn, run)
                except HTTPException as exc:
                    refused = exc.status_code  # 403 or 503, already logged by scope_in
                    raise
                snap = RunSnapshot(
                    conn, context, settings.freshness, settings.cache, began, config.run_timeout
                )
                result = await read(snap)
            return result
    except Exception as exc:
        error = type(exc).__name__
        run_timed_out(config, exc)
    if refused is not None and refused in SCOPE_REFUSALS:
        raise refusal(refused) from None
    raise _unavailable(error) from None
