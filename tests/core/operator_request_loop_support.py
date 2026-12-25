"""The loop of the operator requests under test (M13-21): a time that only the test moves, and
connections that the test can hold, refuse, or lose the answer of. Real PostgreSQL, synthetic
data."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from brain.core import operator_requests as requests
from brain.core.operator_request_loop import RequestLoop
from brain.core.operator_request_steps_policy import Steps
from brain.core.operator_requests import Request
from tests.core.operator_request_support import AConn, put, source

BOUND = 30.0  # of a test that hangs; none waits for it


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(BOUND):
        while not check():
            await asyncio.sleep(0.005)


class Time:
    """A clock and a ``sleep`` that go on when the test says so."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleepers: list[tuple[float, float, asyncio.Future[None]]] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (self.now + seconds, seconds, future)
        self.sleepers.append(entry)
        try:
            await future
        finally:
            self.sleepers.remove(entry)

    def sleeping(self, seconds: float) -> bool:
        return any(entry[1] == seconds and not entry[2].done() for entry in self.sleepers)

    async def asleep(self, seconds: float) -> None:
        """Until something sleeps for exactly ``seconds``."""
        await until(lambda: self.sleeping(seconds))

    def go_on(self, seconds: float) -> None:
        self.now += seconds
        for due, _, future in list(self.sleepers):
            if due <= self.now and not future.done():
                future.set_result(None)


class _Connection(psycopg.AsyncConnection[Any]):
    lose = False

    @contextlib.asynccontextmanager
    async def transaction(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        outermost = self.info.transaction_status == TransactionStatus.IDLE
        async with super().transaction(*args, **kwargs) as made:
            yield made
        if self.lose and outermost:
            raise psycopg.OperationalError("the answer to the commit is lost")


@dataclass
class Rig:
    """One loop, what it was given to carry out, and the database behind it."""

    url: str
    conn: AConn
    performer: str = "worker"
    time: Time = field(default_factory=Time)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    carry: Callable[[Request, Steps], Awaitable[str | None]] | None = None
    allowed: Callable[[str], Awaitable[bool]] | None = None
    carried: list[int] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    away: bool = False
    lose: bool = False
    opened: int = 0
    open: int = 0
    most: int = 0
    held: asyncio.Event | None = None

    def __post_init__(self) -> None:
        self.loop = RequestLoop(
            self.performer,
            connect=self.connect,
            carry_out=self._carry,
            may_act=self._may_act,
            stop=self.stop,
            sleep=self.time.sleep,
            clock=self.time.clock,
        )

    @contextlib.asynccontextmanager
    async def connect(self) -> AsyncIterator[AConn]:
        self.opened += 1
        self.open += 1
        self.most = max(self.most, self.open)
        try:
            if self.held is not None:
                await self.held.wait()
            if self.away:
                raise psycopg.OperationalError("CANARY-AWAY")
            conn = await _Connection.connect(self.url, autocommit=True)
            conn.lose = self.lose
            async with conn:
                yield conn
        finally:
            self.open -= 1

    async def _carry(self, request: Request, ended: Steps) -> str | None:
        self.carried.append(request.number)
        if self.carry is not None:
            return await self.carry(request, ended)
        for _ in request.steps:
            ended("done")
        return None

    async def _may_act(self, conn: AConn, name: str) -> bool:
        self.asked.append(name)
        return True if self.allowed is None else await self.allowed(name)

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[asyncio.Task[None]]:
        task = asyncio.create_task(self.loop.run())
        try:
            yield task
            if not self.stop.is_set():
                assert not task.done(), "the loop ended by itself"
        finally:
            self.stop.set()
            try:
                await asyncio.wait_for(task, BOUND)
            finally:
                task.cancel()

    async def pass_time(self, until_: float, pauses: tuple[float, ...]) -> None:
        """Go on to ``until_``, in the steps in which the loop is known to sleep."""
        for pause in itertools.cycle(pauses):
            if self.time.now >= until_:
                return
            await self.time.asleep(pause)
            self.time.go_on(pause)

    async def idle(self) -> None:
        """Until it rests, because there is no request or after an error."""
        seen = 0
        async with asyncio.timeout(BOUND):
            while seen < 3:  # a transaction may take as long as a rest, and one may just have ended
                seen = seen + 1 if self.time.sleeping(30.0) and self.open == 0 else 0
                await asyncio.sleep(0.01)

    async def add(self, *, confirmed: bool = False, **columns: Any) -> int:
        """A queued request that this performer can carry out."""
        if "steps" not in columns:
            columns |= await steps_of(self.conn, self.performer, person=confirmed)
        columns = {"performer": self.performer, **columns}
        return await put(self.conn, "queued", needs_person=confirmed, **columns)

    async def get(self, number: int) -> Request:
        found = await requests.get(self.conn, number)
        assert found is not None
        return found

    async def ended(self, number: int) -> Request:
        async with asyncio.timeout(BOUND):
            while (found := await self.get(number)).state not in ("done", "failed"):
                await asyncio.sleep(0.005)
        return found


async def steps_of(conn: AConn, performer: str, *, person: bool) -> dict[str, Any]:
    """The columns of a request for ``performer`` that needs a person, or not."""
    if performer == "console":
        steps = [{"action": "enable"} if person else {"action": "test"}]
        return {"steps": steps, "source_id": await source(conn)}
    if performer == "worker":
        return {"steps": [{"action": "rebuild_index" if person else "check_index"}]}
    return {"steps": [{"action": "purge" if person else "count_purge"}]}


def outcomes(request: Request) -> list[tuple[str, str, str | None]]:
    assert request.result is not None
    return [(s["action"], s["outcome"], s["code"]) for s in request.result["steps"]]
