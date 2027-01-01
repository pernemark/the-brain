"""When ``GET /related/{asset_id}`` answers (``docs/work/M10-21.md`` criteria 4, 5 and 7).

The real route on real PostgreSQL with a pool of one connection; the clock of the turns moves only
when the test moves it, so no test races against it. Synthetic data only.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from brain.api import related_route
from brain.api.walk_turns import STEP, Left, Turns
from brain.core.identity import AuthenticationUndecided
from brain.relationships import traversal
from tests.api.loop_clock import LoopClock
from tests.api.read_support import (
    INVALID_REQUEST_BODY,
    NOT_FOUND_BODY,
    pool_settings,
    reads_app,
)
from tests.api.run_support import UNAVAILABLE_BODY, new_service
from tests.api.test_related_route import NEVER, READERS, World
from tests.api.walk_clock import ManualClock, settle
from tests.relationships.support import AConn

pytestmark = pytest.mark.anyio


class Watched(Turns):
    """The route's turns, which note who waits for a step."""

    def __init__(self, clock: ManualClock) -> None:
        super().__init__(timer=lambda: clock)
        self.holding: list[float] = []

    async def _until(self, due: float, left: Left) -> None:
        self.holding.append(due)
        await super()._until(due, left)

    @property
    def queued(self) -> int:
        return sum(len(line) for line in self._lines.values())


@dataclass
class Held:
    world: World
    clock: ManualClock
    turns: Watched
    walks: list[float] = field(default_factory=list)  # when each walk began
    tasks: list[asyncio.Task[Any]] = field(default_factory=list)

    def service(self, name: str = "gateway") -> str:
        return self.world.reads.token("service", name)

    def send(
        self, path: str = "", token: str | None = None, **kw: Any
    ) -> asyncio.Task[httpx.Response]:
        path = path or f"/related/{self.world.docs['root'].id}"
        sent = asyncio.ensure_future(self.world.reads.get(path, token or self.service(), **kw))
        self.tasks.append(sent)
        return sent

    async def at_once(self, sent: asyncio.Task[httpx.Response]) -> httpx.Response:
        """The answer, with the clock left where it is."""
        return await asyncio.wait_for(sent, 20)

    async def at_step(self, sent: asyncio.Task[httpx.Response], step: int) -> httpx.Response:
        """The answer, which is not there just before ``step`` and is there at it."""
        await self.clock.move_to((step - 0.01) * STEP)
        await asyncio.sleep(0.05)
        assert not sent.done()
        await self.clock.move_to(step * STEP)
        return await asyncio.wait_for(sent, 20)


async def until(condition: Callable[[], bool]) -> None:
    for _ in range(4000):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("it never came")


@pytest.fixture
async def held(
    db_url: str, aconn: AConn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Held]:
    clock = ManualClock()
    turns = Watched(clock)
    monkeypatch.setattr(related_route, "Turns", lambda: turns)
    made = Held(None, clock, turns)  # type: ignore[arg-type]
    real = vars(related_route)["related"]

    async def walked(*args: Any, **kw: Any) -> Any:
        made.walks.append(clock.now)
        return await real(*args, **kw)

    monkeypatch.setattr(related_route, "related", walked)
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=None)
    async with reads.app.router.lifespan_context(reads.app):
        world = made.world = World(aconn, reads, NEVER)
        world.source = await world.new_source()
        for name in ("gateway", "other"):
            await new_service(aconn, name, [world.source], (READERS,))
        await world.doc("root")
        await world.doc("one")
        await world.record("root", world.claim("root", "one"))
        yield made
        for left_over in made.tasks:  # after a failed test: nothing waits for the clock
            left_over.cancel()
        await asyncio.gather(*made.tasks, return_exceptions=True)


# ---- 4: what waits and what does not ---------------------------------------------------------


@pytest.mark.parametrize("outcome", ["answer", "not-found", "forbidden", "unavailable"])
async def test_every_outcome_after_the_rate_limit_waits_for_its_step(
    held: Held, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    path, token = "", held.service()
    if outcome == "not-found":
        path = f"/related/{NEVER}"
    elif outcome == "forbidden":
        token = held.service("nobody")
    elif outcome == "unavailable":
        # Criterion 7: a failure of the set read is a 503, never an answer.
        async def fail(*args: Any, **kw: Any) -> Any:
            raise psycopg.OperationalError("made-up")

        monkeypatch.setattr(traversal, "not_hidden", fail)
    sent = held.send(path, token)
    await until(lambda: bool(held.turns.holding))
    answer = await held.at_step(sent, 1)
    expected = {"answer": 200, "not-found": 404, "forbidden": 403, "unavailable": 503}
    assert answer.status_code == expected[outcome]
    if outcome == "not-found":
        assert answer.content == NOT_FOUND_BODY
    if outcome == "unavailable":
        assert answer.content == UNAVAILABLE_BODY
    assert held.turns._lines == {}  # no identity is kept once its step has passed


@pytest.mark.parametrize("refusal", ["query", "path", "token"])
async def test_a_refusal_before_is_answered_at_once(held: Held, refusal: str) -> None:
    path = f"/related/{held.world.docs['root'].id}"
    first = held.send()
    await until(lambda: bool(held.turns.holding))  # the caller has a turn that is not over
    if refusal == "query":
        answer = await held.at_once(held.send(f"{path}?depth=9"))
        assert (answer.status_code, answer.content) == (400, INVALID_REQUEST_BODY)
    elif refusal == "path":
        assert (await held.at_once(held.send("/related/x"))).status_code == 404
    else:
        assert (await held.at_once(held.send(path, "not-a-token"))).status_code == 401
    assert held.turns.queued == 0
    await held.clock.move_to(STEP)
    assert (await held.at_once(first)).status_code == 200


async def test_a_failed_authentication_is_answered_at_once(held: Held) -> None:
    class Broken:
        async def authenticate(self, credentials: str) -> Any:
            raise AuthenticationUndecided("made-up")

    held.world.reads.configure(authenticator=Broken())
    answer = await held.at_once(held.send())
    assert answer.status_code == 503
    assert held.turns.holding == []


async def test_a_rate_limit_is_answered_at_once(
    db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ManualClock()
    monkeypatch.setattr(related_route, "Turns", lambda: Turns(timer=lambda: clock))
    settings = pool_settings(db_url, tmp_path, api_rate_limit_per_second=1, api_rate_limit_burst=1)
    reads = reads_app(settings, mapping=None)
    async with reads.app.router.lifespan_context(reads.app):
        token = reads.token("service", "nobody")
        first = asyncio.ensure_future(reads.get(f"/related/{NEVER}", token))
        await until(lambda: clock.waiting > 0)
        refused = await asyncio.wait_for(reads.get(f"/related/{NEVER}", token), 20)
        assert refused.status_code == 429
        assert not first.done()
        await clock.move_to(STEP)
        assert (await first).status_code == 403


# ---- 5 and decision 3: one walk at a time, nothing held ---------------------------------------


async def test_one_identity_has_one_walk_whomever_it_acts_for(held: Held) -> None:
    """Two tokens of one service identity, and a header that names a person."""
    first = held.send(headers=[("X-Brain-Identity", "alice")])
    await until(lambda: bool(held.turns.holding))
    second = held.send(headers=[("X-Brain-Identity", "bob")])
    await until(lambda: held.turns.queued == 1)
    assert held.walks == [0.0]
    assert (await held.at_step(first, 1)).status_code == 200
    await until(lambda: len(held.turns.holding) == 2)
    assert held.walks == [0.0, STEP]
    assert (await held.at_step(second, 2)).status_code == 200


async def test_the_turns_hold_the_identity_and_nothing_else(held: Held) -> None:
    """``docs/work/M10-21.md`` criterion 6 (a): one at work, two waiting, two people behind."""
    people = ["alice-person", "bob-person", "alice-person"]
    sent = [held.send(headers=[("X-Brain-Identity", person)]) for person in people[:1]]
    await until(lambda: bool(held.turns.holding))
    for queued, person in enumerate(people[1:], 1):
        sent.append(held.send(headers=[("X-Brain-Identity", person)]))
        await until(lambda n=queued: held.turns.queued == n)  # type: ignore[misc]

    assert set(vars(Turns())) == {"_step", "_timer", "_lines"}
    assert set(vars(held.turns)) == {"_step", "_timer", "_lines", "holding"}  # the test's own
    lines = held.turns._lines
    assert list(lines) == [("service", "gateway")]
    waiting = list(lines["service", "gateway"])
    assert len(waiting) == 2
    assert all(type(one) is asyncio.Future for one in waiting)
    shown = repr(lines)
    for asset in held.world.docs.values():
        assert str(asset.id) not in shown
        assert str(asset.id).replace("-", "") not in shown
    assert not any(person in shown for person in people)

    await held.clock.move_to(STEP)
    assert type(waiting[0].result()) is float
    for step, one in enumerate(sent, 1):
        await until(lambda n=step: len(held.turns.holding) >= n)  # type: ignore[misc]
        await held.clock.move_to(step * STEP)
        assert (await held.at_once(one)).status_code == 200
    assert held.turns._lines == {}


def test_the_route_reads_only_the_kind_and_the_name_of_the_caller() -> None:
    """``docs/work/M10-21.md`` criterion 6 (c)."""
    tree = ast.parse(Path(related_route.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "brain.core.identity"
        for alias in node.names
    }
    assert imported == {"Caller"}
    typed = {
        node.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.arg)
        and node.annotation is not None
        and "Caller" in ast.unparse(node.annotation)
    }
    assert typed == {"caller"}
    names = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in typed]
    read = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in typed
    ]
    assert {node.attr for node in read} == {"kind", "identity"}
    assert len(names) == len(read)  # the caller is never passed on whole


async def test_another_identity_does_not_wait(held: Held) -> None:
    first = held.send()
    await until(lambda: len(held.turns.holding) == 1)
    queued = held.send()
    await until(lambda: held.turns.queued == 1)
    other = held.send(token=held.service("other"))
    await until(lambda: len(held.turns.holding) == 2)
    await held.clock.move_to(STEP)
    assert (await held.at_once(first)).status_code == 200
    assert (await held.at_once(other)).status_code == 200
    assert not queued.done()
    await until(lambda: len(held.turns.holding) == 3)
    assert (await held.at_step(queued, 2)).status_code == 200


async def test_a_waiting_request_holds_no_connection(held: Held) -> None:
    """The pool has one connection: another route is served during both kinds of wait."""
    other_route = f"/_test/asset/{held.world.docs['root'].id}"
    first = held.send()
    await until(lambda: bool(held.turns.holding))
    assert (await held.at_once(held.send(other_route))).status_code == 200  # at its step
    second = held.send()
    await until(lambda: held.turns.queued == 1)
    assert (await held.at_once(held.send(other_route))).status_code == 200  # in the queue
    await held.clock.move_to(STEP)
    await held.at_once(first)
    await until(lambda: len(held.turns.holding) == 2)
    assert (await held.at_step(second, 2)).status_code == 200


async def test_the_wait_does_not_count_to_the_hold_bound_of_the_run(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    held.world.reads.configure(run_timeout=30.0)
    loop_clock = LoopClock(monkeypatch)
    sent = held.send()
    await until(lambda: bool(held.turns.holding))
    loop_clock.pass_seconds(31)  # longer than the bound, in the loop's clock
    await asyncio.sleep(0.05)
    assert not sent.done()
    await held.clock.move_to(STEP)
    assert (await held.at_once(sent)).status_code == 200


async def test_a_wait_past_the_hold_bound_is_a_503_at_a_step(held: Held) -> None:
    # 5 seconds for each run, in real time, and 20 steps: the last request waits for 21 turns.
    held.world.reads.configure(run_timeout=5.0)
    steps = round(5.0 / STEP)
    sent = [held.send()]
    await until(lambda: bool(held.turns.holding))

    async def one_more(queued: int) -> None:
        sent.append(held.send())
        await until(lambda: held.turns.queued == queued)

    for queued in range(1, steps + 2):
        await one_more(queued)

    async def next_walk(step: int) -> None:
        await held.clock.move_to(step * STEP)
        await until(lambda: len(held.turns.holding) == step + 1)

    for step in range(1, steps):
        await next_walk(step)
    assert not sent[steps + 1].done()
    await held.clock.move_to(steps * STEP)
    late = await held.at_once(sent[steps + 1])
    assert (late.status_code, late.content) == (503, UNAVAILABLE_BODY)
    await held.clock.move_to((steps + 2) * STEP)
    statuses = [(await held.at_once(one)).status_code for one in sent[:steps]]
    assert statuses == [200] * steps
    await held.clock.move_to((steps + 4) * STEP)
    await asyncio.wait_for(sent[steps], 20)
    assert held.turns._lines == {}


class Caller:
    """One request straight to the app, from a client that may leave."""

    def __init__(self, held: Held) -> None:
        self.gone = asyncio.Event()
        self.sent: list[Any] = []
        path = f"/related/{held.world.docs['root'].id}"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"authorization", f"Bearer {held.service()}".encode())],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
            "state": {},
        }
        read = False

        async def receive() -> dict[str, Any]:
            nonlocal read
            if not read:
                read = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self.gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: Any) -> None:
            self.sent.append(message)

        self.task = asyncio.ensure_future(held.world.reads.app(scope, receive, send))


@pytest.mark.parametrize("where", ["queue", "step"])
async def test_a_client_that_leaves_leaves_nothing_behind(held: Held, where: str) -> None:
    await settle()
    before = asyncio.all_tasks()
    first = Caller(held)
    await until(lambda: bool(held.turns.holding))
    second = Caller(held)
    await until(lambda: held.turns.queued == 1)
    if where == "queue":
        second.gone.set()
        await asyncio.wait_for(second.task, 20)
        await held.clock.move_to(STEP)
        await asyncio.wait_for(first.task, 20)
    else:
        first.gone.set()
        await asyncio.wait_for(first.task, 20)  # its wait is over
        await settle()
        assert held.walks == [0.0]  # its turn is not
        await held.clock.move_to(STEP)
        await until(lambda: len(held.turns.holding) == 2)
        assert held.walks == [0.0, STEP]
        await held.clock.move_to(2 * STEP)
        await asyncio.wait_for(second.task, 20)
    await settle()
    assert held.turns._lines == {}
    assert asyncio.all_tasks() - before == set()
