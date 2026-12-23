"""One operator read: the check, the snapshot, the bound and the fixed answers.

Every route of the operator app that reads the catalog goes through :meth:`OperatorReads.read`
(``docs/work/M13-5.md`` decision 2), so there is one operator check and one mapping of failures:

1. phase one (``operator_access.authenticate_operator``), with no connection borrowed: 401 or 403;
2. one connection and one ``REPEATABLE READ READ ONLY`` snapshot (``read_snapshot``), the whole
   bounded by ``BRAIN_OPERATOR_TIMEOUT_SECONDS``; inside it phase two
   (``operator_access.confirm_operator``, 403), then the route's own read;
3. any other failure is the one fixed 503, logged by class name only and raised without a chained
   exception.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager

from brain.config import Settings
from brain.core.identity import CallerAuthenticator
from brain.operations import operator_access
from brain.operations.read_snapshot import Connection, read_snapshot

ConnectionFactory = Callable[[], AbstractAsyncContextManager[Connection]]


class OperatorReads:
    """What a checked read needs; built once per app. Holds no caller and no credential."""

    def __init__(
        self,
        settings: Settings,
        authenticator: CallerAuthenticator | None,
        connections: ConnectionFactory,
    ) -> None:
        self.operators = operator_access.operator_names(settings.operator_identities)
        self.authenticator = authenticator
        self.connections = connections
        self.timeout = settings.operator_timeout_seconds

    def __repr__(self) -> str:
        return "<OperatorReads>"

    async def read[T](
        self, authorization: list[str], action: Callable[[Connection], Awaitable[T]]
    ) -> T:
        """``action`` on the snapshot's connection for an operator, or a fixed 401, 403 or 503."""
        name = await operator_access.authenticate_operator(
            self.authenticator, authorization, self.operators
        )
        refused: int | None = None
        error = ""
        try:
            async with asyncio.timeout(self.timeout):
                async with (
                    self.connections() as conn,
                    read_snapshot(conn, timeout_seconds=self.timeout),
                ):
                    try:
                        await operator_access.confirm_operator(conn, name)
                    except Exception as exc:
                        refused = getattr(exc, "status_code", None)  # 403 or 503, logged there
                        raise
                    return await action(conn)
        except Exception as exc:
            error = type(exc).__name__
        if refused == 403:
            raise operator_access.refusal(403) from None
        if refused == 503:
            raise operator_access.refusal(503) from None
        raise operator_access.unavailable(error) from None
