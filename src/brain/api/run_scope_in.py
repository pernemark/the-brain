"""Phase two of a run identity: the run's context, read inside the caller's snapshot (spec D4, D5).

:func:`scope_in` reads through the connection it is given, inside the caller's snapshot
(``brain.api.snapshot``), and never begins, commits or ends a transaction. For a ``service``
caller the identity is loaded by its exact name (``service_identities.load``) and its entitlement
built by ``evaluator.service_entitlement``; for a ``user`` the entitlement is built by
``evaluator.user_entitlement``. So identity, entitlement and every read of the run share one
snapshot.

The requested run scope is narrowed to the entitlement by ``scope_policy.intersect`` alone; nothing
here decides what anyone may see. A dropped source leaves only the ``scope_incomplete`` warning,
whatever the reason it was dropped. 403: an unknown or disabled service identity. 503: the
database, a stored service identity or anything else failed. Every refusal is a fixed answer of
``brain.api.refusals``, raised outside any ``except`` block, and nothing logs an exception's text.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from fastapi import HTTPException

from brain.api.refusals import refusal as _refusal
from brain.api.snapshot import Connection
from brain.core import service_identities
from brain.core.identity import Caller
from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.scope_policy import EffectiveScope, Entitlement, intersect

SCOPE_INCOMPLETE: Final = "scope_incomplete"
# The answers scope_in gives itself; any other failure in the snapshot is 503.
SCOPE_REFUSALS: Final = frozenset({403, 503})

# The records keep the logger name they had before phase two moved here.
_log = logging.getLogger("brain.api.run_identity")


@dataclass(frozen=True)
class RunContext:
    """The subject a run acts as, the scope it covers and its warnings (D4)."""

    subject: Subject
    scope: EffectiveScope
    warnings: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<RunContext {self.subject.kind} {self.scope!r} warnings={self.warnings}>"


@dataclass(frozen=True)
class CallerRun:
    """The first phase of a run: who the caller is and what it asked for. No database state.

    ``subject`` is the mapped user subject, or ``None`` for a service (its subject comes from the
    stored identity, read inside the snapshot)."""

    caller: Caller
    requested: frozenset[UUID] | None
    subject: Subject | None

    def __repr__(self) -> str:
        return f"<CallerRun {self.caller.kind}>"


def unavailable(error: str) -> HTTPException:
    """The fixed 503, logged with the class name only."""
    # The class name only: an exception's text can carry an identity, a principal or a row.
    _log.warning("run identity unavailable", extra={"fields": {"error": error}})
    return _refusal(503)


async def _service_run(conn: Connection, caller: Caller) -> tuple[Subject, Entitlement]:
    unknown = False
    error = ""
    try:
        # The name exactly as authenticated: no folding, trimming or normalising.
        identity = await service_identities.load(conn, caller.identity)
        entitlement = await evaluator.service_entitlement(conn, identity)
        return identity.subject(), entitlement
    except service_identities.UnknownServiceIdentity:
        unknown = True
    except Exception as exc:
        error = type(exc).__name__
    if unknown:
        raise _refusal(403) from None
    raise unavailable(error) from None


async def _user_run(conn: Connection, subject: Subject) -> tuple[Subject, Entitlement]:
    error = ""
    try:
        return subject, await evaluator.user_entitlement(conn, subject)
    except Exception as exc:
        error = type(exc).__name__
    raise unavailable(error) from None


async def scope_in(conn: Connection, run: CallerRun) -> RunContext:
    """Phase two: the :class:`RunContext` of ``run``, read through ``conn`` in the caller's
    snapshot. Begins, commits and ends no transaction."""
    if run.caller.kind == "service":
        subject, entitlement = await _service_run(conn, run.caller)
    elif run.caller.kind == "user" and run.subject is not None:
        subject, entitlement = await _user_run(conn, run.subject)
    else:
        raise unavailable("NoSubject") from None
    error = ""
    try:
        # A non-empty entitlement acts with exactly the subject's principals (M02-10 1).
        if entitlement.principals and entitlement.principals != subject.principals:
            raise ValueError("an entitlement holds other principals than its subject")
        scope = intersect(run.requested, entitlement)
        return RunContext(subject, scope, (SCOPE_INCOMPLETE,) if scope.narrowed else ())
    except Exception as exc:
        error = type(exc).__name__
    raise unavailable(error) from None
