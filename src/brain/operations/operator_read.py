"""One operator read or write: the check, the transaction, the bound and the fixed answers.

Every route of the operator app that uses the catalog goes through :class:`OperatorReads`
(``docs/work/M13-5.md`` decision 2, ``docs/work/M13-6.md`` decision 6), so there is one operator
check and one mapping of failures:

1. phase one (:meth:`OperatorReads.authenticate`), with no connection borrowed and with the
   authenticator of the door through which the request came: 401 or 403, or 503 when nobody could
   judge the token. It gives an :class:`Operator`, which every transaction below asks for. A
   request with several transactions authenticates once;
2. one connection and one transaction: a ``REPEATABLE READ READ ONLY`` snapshot for a read
   (``read_snapshot``), a READ COMMITTED transaction for a write (``write_transaction``). Inside
   it, first, phase two (``operator_access.confirm_operator``, 403), then the route's own action;
3. any other failure is the one fixed 503, logged by class name only and raised without a chained
   exception. An ``HTTPException`` of the action is such a failure too.

Each transaction, the wait for its connection included, runs in a task of its own
(``brain.core.own_task``): when the caller is cancelled it is cancelled once, and the
caller goes on only when it has ended, with its statement. One that ends with its connection closed
may have left a statement in the server, and is counted there.

The transactions of one request share a :class:`Budget` of ``BRAIN_OPERATOR_TIMEOUT_SECONDS``. A
read can have a bound of its own in the place of that setting (``docs/work/M13-20.md`` decision 6).

A write's action refuses by raising ``onboard_source.Refused``: everything is rolled back, and the
refusal is given back as a value. After a 503 of a write nobody can say whether it was committed.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol

from psycopg.pq import TransactionStatus

from brain.config import Settings
from brain.core import service_identities
from brain.core.identity import CallerAuthenticator
from brain.core.own_task import LostStatements, OwnTasks
from brain.core.run_bound import run_bound
from brain.operations import operator_access
from brain.operations.onboard_source import Refused
from brain.operations.read_snapshot import Connection, read_snapshot
from brain.operations.write_transaction import write_transaction

_NO_WORD = frozenset({TransactionStatus.ACTIVE, TransactionStatus.UNKNOWN})
"""A connection that was closed, or whose statement has not ended: the server may work on it."""

STOPS: Final = "mcp, switching off"
"""The key in :attr:`OperatorReads.lost` of what ``disable_source`` lost, beside the doors."""

ConnectionFactory = Callable[[], AbstractAsyncContextManager[Connection]]


class _Transaction(Protocol):
    def __call__(
        self, conn: Connection, *, timeout_seconds: int
    ) -> AbstractAsyncContextManager[Connection]: ...


@dataclass(frozen=True, repr=False)
class Operator:
    """A caller that passed phase one. Made by :meth:`OperatorReads.authenticate`, and by
    :meth:`OperatorReads.stored_operator` for the one in whose name a request is carried out.
    ``stops``: it asks for the emergency stop."""

    name: str
    door: str
    stops: bool = False

    def __repr__(self) -> str:
        return "<Operator>"

    @property
    def counted(self) -> str:
        """Where a statement counts that this request leaves in the server: one of another tool
        never holds back ``disable_source``, nor one of that tool another (M13-17)."""
        return STOPS if self.stops and self.door == operator_access.MCP else self.door


class Budget:
    """The seconds that all transactions of one request may take together; None: no bound."""

    def __init__(self, seconds: float | None) -> None:
        self._left = seconds
        self._since: float | None = None  # when the block began that spends now

    def left(self) -> float:
        """The seconds that are left now, also inside :meth:`spend`; without a bound infinite."""
        if self._left is None:
            return math.inf
        if self._since is None:
            return self._left
        return self._left - (asyncio.get_running_loop().time() - self._since)

    @asynccontextmanager
    async def spend(self) -> AsyncIterator[None]:
        """``TimeoutError`` when what is left is used up inside the block, which then has two more
        seconds to end (``brain.core.run_bound``)."""
        self._since = asyncio.get_running_loop().time()
        try:
            async with run_bound(self._left):
                yield
        finally:
            if self._left is not None:
                self._left = max(0.0, self.left())
            self._since = None


def _ignored(error: str) -> None:
    pass


def _plain(refused: Refused) -> Refused:
    """The refusal without its traceback, whose frames hold the request."""
    return Refused(refused.code, str(refused), field=refused.field, source_id=refused.source_id)


class OperatorReads:
    """What a checked read or write needs; built once per app. Holds no caller, no credential."""

    def __init__(
        self,
        settings: Settings,
        authenticator: CallerAuthenticator | None,
        connections: ConnectionFactory,
        mcp_authenticator: CallerAuthenticator | None = None,
    ) -> None:
        self.operators = operator_access.operator_names(settings.operator_identities)
        self.authenticators: Mapping[str, CallerAuthenticator | None] = MappingProxyType(
            {operator_access.CONSOLE: authenticator, operator_access.MCP: mcp_authenticator}
        )
        self.connections = connections
        self.timeout = settings.operator_timeout_seconds
        self.tasks = OwnTasks()
        self.lost = MappingProxyType(
            {each: LostStatements() for each in (*self.authenticators, STOPS)}
        )
        """What requests may have left in the server, by :attr:`Operator.counted`."""

    def __repr__(self) -> str:
        return "<OperatorReads>"

    def budget(self) -> Budget:
        return Budget(self.timeout)

    async def authenticate(self, authorization: list[str], door: str) -> Operator:
        """Phase one: a listed service caller for ``door``, or the fixed 401, 403 or 503. No
        connection."""
        return Operator(
            await operator_access.authenticate_operator(
                self.authenticators.get(door), authorization, self.operators, door
            ),
            door,
        )

    def stored_operator(self, name: str) -> Operator:
        """Phase one for a name that a request holds, without a token: it is still listed, or the
        fixed 403. ``brain.operations.request_performer`` alone may ask for this (an architecture
        rule): whoever can, acts as any operator."""
        if name not in self.operators:
            raise operator_access.refusal(403)
        fits = name == operator_access.MCP_NAME
        return Operator(name, operator_access.MCP if fits else operator_access.CONSOLE)

    async def may_act(self, conn: Connection, name: str) -> bool:
        """Whether this name is an operator now: listed, and enabled in the catalog."""
        return name in self.operators and await service_identities.is_enabled(conn, name)

    async def read[T](
        self, authorization: list[str], door: str, action: Callable[[Connection], Awaitable[T]]
    ) -> T:
        """``action`` on the snapshot's connection for an operator, or a fixed 401, 403 or 503."""
        return await self.read_as(await self.authenticate(authorization, door), action)

    async def read_as[T](
        self,
        operator: Operator,
        action: Callable[[Connection], Awaitable[T]],
        budget: Budget | None = None,
        *,
        timeout_seconds: int | None = None,
    ) -> T:
        """:meth:`read` for a caller that passed phase one. ``timeout_seconds`` bounds the whole
        read and each statement in the place of the setting."""
        seconds = self.timeout if timeout_seconds is None else timeout_seconds
        found = await self._run(
            read_snapshot, operator, action, budget or Budget(seconds), _ignored, seconds
        )
        if isinstance(found, Refused):  # the caller of a read refuses, with what was found
            raise operator_access.unavailable("Refused")
        return found

    async def write[T](
        self,
        operator: Operator,
        action: Callable[[Connection], Awaitable[T]],
        budget: Budget,
        failed: Callable[[str], None] = _ignored,
    ) -> T | Refused:
        """``action`` in one transaction. Its result once the commit has returned; its refusal,
        with everything rolled back; or the fixed 403 or 503. ``failed`` gets the class name of
        what else stopped it, a cancellation included."""
        return await self._run(write_transaction, operator, action, budget, failed)

    async def _run[T](
        self,
        transaction: _Transaction,
        operator: Operator,
        action: Callable[[Connection], Awaitable[T]],
        budget: Budget,
        failed: Callable[[str], None],
        seconds: int | None = None,
    ) -> T | Refused:
        refused: int | None = None
        error = ""
        bound = seconds or self.timeout

        async def work() -> T:
            nonlocal refused
            async with budget.spend(), self.connections() as conn:
                try:
                    async with transaction(conn, timeout_seconds=bound):
                        try:
                            await operator_access.confirm_operator(conn, operator.name)
                        except Exception as exc:
                            refused = getattr(exc, "status_code", None)  # 403 or 503, logged there
                            raise
                        return await action(conn)
                finally:
                    if conn.info.transaction_status in _NO_WORD:
                        self.lost[operator.counted].add(bound)

        try:
            return await self.tasks.run(work)
        except Refused as exc:
            return _plain(exc)
        except Exception as exc:
            error = type(exc).__name__
        except BaseException as exc:
            failed(type(exc).__name__)
            raise
        if refused == 403:
            raise operator_access.refusal(403) from None
        failed(error)
        if refused == 503:
            raise operator_access.refusal(503) from None
        raise operator_access.unavailable(error) from None
