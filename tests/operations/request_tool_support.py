"""The requests over MCP under test (M13-29): the console's app with both doors, the part that
carries requests out, and a time for it that only the test moves. Every answer about a request is
held against the contract (``tests/console/request_contract.py``). Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from brain.core.asgi_call import request
from brain.core.connector_api import Source
from brain.operations import app
from brain.operations.operator_read import OperatorReads
from brain.operations.request_performer import RequestPerformer
from brain.operations.test_place import Place
from tests.console import request_contract as contract
from tests.core.operator_request_loop_support import Time
from tests.core.operator_request_support import AConn, put, row, update
from tests.mcp.support import MODERN, Told
from tests.operations.console_write_support import Bench, seen
from tests.operations.mcp_support import Server
from tests.operations.mcp_write_support import Doors, code, doors
from tests.operations.support import REQUEST_ID

REQUESTS = "/api/requests"
BOUND = 30.0  # of a test that hangs; none waits for it
OPEN = ("waiting", "queued", "running")
CHECKED = (200, 201, 202, 404, 409, 413, 422)
Json = dict[str, Any]


async def until(check: Callable[[], object]) -> None:
    async with asyncio.timeout(BOUND):
        while not check():
            await asyncio.sleep(0.005)


def contract_line(method: str, path: str) -> str:
    bare = path.partition("?")[0].lstrip("/")
    return f"{method} {re.sub(r'/requests/[^/]+', '/requests/{number}', bare)}"


def checked(method: str, path: str, status: int, body: bytes, *known: str) -> None:
    """The answer keeps to the contract, but for the problems that are ``known``."""
    identities = "identit" in path.partition("?")[0]
    if identities and status != 202:  # not a request (M12-85)
        return
    if status in CHECKED:
        line = contract_line(method, path)
        if method in ("PUT", "POST") and status == 202:  # it became a request (M13-25, M12-85)
            line, status = "POST api/requests", 201
        if status == 404 and line not in contract.REQUESTS:  # a path that is none
            line = "GET api/requests/{number}"
        found = contract.problems(line, status, json.loads(body))
        assert found == [*known], body.decode()


def sent_for(seen: Json) -> Json:
    """What the page sends to confirm the request that it shows."""
    detail = seen["source_detail"]
    return {
        "shown_digest": None if detail is None else detail["settings_digest"],
        "shown_state": seen["source_state"],
        "asked_at": seen["asked_at"],
    }


async def put_ended(
    conn: AConn,
    state: str,
    steps: Sequence[Json] = ({"action": "enable"},),
    code: str | None = None,
    **columns: Any,
) -> int:
    """A row that ended as ``state``, with a result as this version writes it: each step whose
    action is a text is ``done``, or was never begun."""
    outcome = "done" if state == "done" else "not_started"
    names = [step.get("action") for step in steps]
    result = {
        "steps": [
            {"action": name, "outcome": outcome, "code": None, "report": None}
            for name in names
            if isinstance(name, str)
        ]
    }
    number = await put(conn, "running", steps=list(steps), **columns)
    values = (state, code, json.dumps(result))
    ends = "state = %s, finished_at = now(), failed_code = %s, result = %s"
    await update(conn, number, ends, *values)
    return number


@dataclass
class Gate:
    """A connector call that waits inside until the test lets it go, or until it is cancelled;
    then it takes until ``over`` to end."""

    entered: asyncio.Event = field(default_factory=asyncio.Event)
    go: asyncio.Event = field(default_factory=asyncio.Event)
    over: asyncio.Event | None = None
    cancelled: int = 0

    async def __call__(self, _: Source) -> None:
        self.entered.set()
        try:
            await self.go.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            if self.over is not None:
                await self.over.wait()
            raise

    async def reached(self) -> None:
        async with asyncio.timeout(BOUND):
            await self.entered.wait()


@dataclass
class Rig:
    """One app: ``bench`` is a person in the console, :meth:`tool` a client."""

    both: Doors
    time: Time
    reads: OperatorReads
    performer: RequestPerformer
    place: Place

    @property
    def bench(self) -> Bench:
        return self.both.bench

    @property
    def server(self) -> Server:
        return self.both.server

    # --- the client ---------------------------------------------------------------------------

    async def tool(self, name: str, *known: str, mode: str = MODERN, **arguments: Any) -> Told:
        """A call, whose text is the route's body byte for byte, and keeps to the contract."""
        self.server.answered.clear()
        told = await self.server.call(name, arguments, mode=mode)
        if self.server.answered:
            (answer,) = self.server.answered
            if answer.status in CHECKED:
                assert told.text.encode() == answer.body
                assert told.error is (answer.status >= 400)
            checked(answer.method, answer.path, answer.status, answer.body, *known)
        return told

    async def ok(self, name: str, *known: str, **arguments: Any) -> Json:
        told = await self.tool(name, *known, **arguments)
        assert not told.error, told.text
        found: Json = json.loads(told.text)
        return found

    async def refused(self, name: str, **arguments: Any) -> Json:
        """The error of a refusal that changed no row of any table."""
        before = await self.bench.everything()
        error = await self.error(name, **arguments)
        assert await self.bench.everything() == before, error
        return error

    async def error(self, name: str, **arguments: Any) -> Json:
        told = await self.tool(name, **arguments)
        assert told.error, told.text
        if not told.text.startswith("{"):
            return {"code": code(told)}
        found: Json = json.loads(told.text)["error"]
        return found

    @staticmethod
    def about(source: Json, **arguments: Any) -> Json:
        return {"source": source["id"], **seen(source), **arguments}

    async def ask(self, source: Json, **arguments: Any) -> int:
        """The number of a request that nobody has to confirm."""
        found = await self.ok("test_source", **self.about(source, **arguments))
        assert found["request"]["state"] == "queued"
        return int(found["request"]["number"])

    async def get(self, number: int, *known: str) -> Json:
        found: Json = (await self.ok("get_request", *known, number=number))["request"]
        return found

    async def ended(self, number: int) -> Json:
        async with asyncio.timeout(BOUND):
            while (await self.stored(number))["state"] in OPEN:
                await asyncio.sleep(0.005)
        return await self.get(number)

    async def outcome(self, number: int) -> tuple[str, str | None, list[tuple[str, Any]]]:
        """The state, the code, and what became of each step, of a request that ended."""
        found = await self.ended(number)
        steps = [] if found["result"] is None else found["result"]["steps"]
        return found["state"], found["failed_code"], [(s["outcome"], s["code"]) for s in steps]

    async def through(self, method: str, path: str, body: bytes = b"") -> tuple[int, bytes]:
        """A request that no tool makes, through the door of the tools."""
        sent = [(b"authorization", f"Bearer {self.server.token()}".encode())]
        answer = await request(self.server.app, method, path, (), sent, None, body=body, door="mcp")
        if answer.status in CHECKED:
            checked(method, path, answer.status, answer.body)
        return answer.status, answer.body

    async def asked(self, body: bytes) -> tuple[int, Json]:
        """The answer to this body of an ask: the error, or all of it."""
        status, answer = await self.through("POST", REQUESTS, body)
        found: Json = json.loads(answer)
        return status, found.get("error", found)

    # --- the console --------------------------------------------------------------------------

    async def page(self, method: str, path: str, body: bytes = b"", *known: str) -> httpx.Response:
        """A request with the console's token, through the listener."""
        headers = {
            "X-Request-ID": REQUEST_ID,
            "Authorization": f"Bearer {self.bench.console.token()}",
        }
        transport = httpx.ASGITransport(self.server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            answer = await http.request(method, path, headers=headers, content=body)
        assert answer.headers["Cache-Control"] == "no-store"
        checked(method, path, answer.status_code, answer.content, *known)
        return answer

    async def read(self, number: int) -> Json:
        """The request as the page has it on the screen."""
        found: Json = (await self.page("GET", f"{REQUESTS}/{number}")).json()["request"]
        return found

    async def confirm(self, seen: Json, **changes: Any) -> tuple[int, Json]:
        """A person confirms the request that is on the screen: the status, and the error or the
        request."""
        return await self.decide(seen["number"], "confirm", {**sent_for(seen), **changes})

    async def reject(self, number: int) -> tuple[int, Json]:
        return await self.decide(number, "reject", {})

    async def decide(self, number: int, action: str, body: object) -> tuple[int, Json]:
        path = f"{REQUESTS}/{number}/{action}"
        answer = await self.page("POST", path, json.dumps(body).encode())
        found: Json = answer.json()
        return answer.status_code, found.get("error") or found["request"]

    # --- the rows -----------------------------------------------------------------------------

    async def stored(self, number: int) -> Json:
        return await row(self.bench.conn, number)

    async def update(self, number: int, assignments: str, *values: object) -> None:
        await update(self.bench.conn, number, assignments, *values)

    async def rows(self) -> int:
        ((count,),) = await self.bench.rows("SELECT count(*) FROM operator_requests")
        return int(count)

    async def minute(self) -> None:
        """Until both that look once a minute rest: the loop, and the step of a request that nobody
        had to confirm, which looks whether a confirmed one waits (M13-18)."""
        rests = self.time.sleepers
        await until(lambda: [s for _, s, each in rests if not each.done()].count(60.0) == 2)

    async def idle(self) -> None:
        """Until the performer rests: there is no request, or an error came before."""
        loop = self.performer._loop  # a transaction may take as long as a rest, and has this lock
        seen = 0
        async with asyncio.timeout(BOUND):
            while seen < 3:  # a transaction that is about to begin has it soon
                rests = self.time.sleeping(30.0) and not loop._one.locked()
                seen = seen + 1 if rests else 0
                await asyncio.sleep(0.005)


@asynccontextmanager
async def requests(bench: Bench, *, performs: bool = True, **changes: Any) -> AsyncIterator[Rig]:
    """The app of ``bench`` with both doors, started. Without ``performs`` what is asked for stays
    in the queue."""
    time = Time()
    made: list[Any] = []

    def performer(reads: OperatorReads, steps: Any) -> RequestPerformer:
        found = RequestPerformer(reads, steps, sleep=time.sleep, clock=time.clock)
        made.extend((reads, found))
        return found

    def place() -> Place:
        found = Place(time.sleep)
        made.append(found)
        return found

    with pytest.MonkeyPatch.context() as patched:  # they are read when the app is built
        patched.setattr(app, "RequestPerformer", performer)
        patched.setattr(app, "Place", place)
        async with doors(bench, performs=performs, **changes) as both:
            shared, reads, carries = made
            yield Rig(both, time, reads, carries, shared)


__all__ = [
    "REQUESTS",
    "Bench",
    "Gate",
    "Rig",
    "checked",
    "put_ended",
    "requests",
    "sent_for",
    "until",
]
