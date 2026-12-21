"""Retriever adapter, harness and recorded runs (M11-1 criteria 3 and 4). Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from brain.evaluation.harness import run_tasks
from brain.evaluation.retriever import HIT_LIMIT, ReplayRetriever, RetrievedHit
from brain.evaluation.run_record import InvalidRun, RecordedQuery, RecordedRun, dump_run, load_run
from brain.evaluation.tasks import Query, TaskSet, load_tasks
from tests.evaluation.support import link, task_text, write

pytestmark = pytest.mark.anyio


def make_set(tmp_path: Path) -> TaskSet:
    write(tmp_path, "a", task_text("a", queries=2))
    write(tmp_path, "b", task_text("b", queries=1))
    return load_tasks(tmp_path)


class Stub:
    def __init__(self, behave: Callable[[int, Query], object] | None = None) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self.behave = behave

    async def search(self, caller: str, query: Query, limit: int) -> Sequence[RetrievedHit]:
        self.calls.append((caller, query.text, limit))
        if self.behave is None:
            return [RetrievedHit(link("one"))]
        result = self.behave(len(self.calls), query)
        if isinstance(result, BaseException):
            raise result
        return result  # type: ignore[return-value]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.ticks: list[float] = []

    def __call__(self) -> float:
        self.ticks.append(self.now)
        self.now += 0.5
        return self.ticks[-1]


async def test_warm_up_first_and_untimed(tmp_path: Path) -> None:
    tasks = make_set(tmp_path)
    stub = Stub()
    clock = Clock()
    run = await run_tasks(tasks, stub, clock=clock)
    assert [c[1] for c in stub.calls] == ["query 0", "query 1", "query 0"] * 2
    assert len(clock.ticks) == 6  # the clock is read twice per timed query only
    assert all(c[2] == 10 == HIT_LIMIT and c[0] == "planner" for c in stub.calls)
    assert [(q.task, q.index) for q in run.queries] == [("a", 0), ("a", 1), ("b", 0)]
    assert run.task_set_digest == tasks.digest
    assert run.corpus == tasks.corpus


async def test_millis_are_clock_differences_rounded_up(tmp_path: Path) -> None:
    tasks = make_set(tmp_path)
    readings = iter([0.0, 0.0012, 1.0, 1.25, 2.0, 2.0])
    run = await run_tasks(tasks, Stub(), clock=lambda: next(readings))
    assert [q.millis for q in run.queries] == [2, 250, 0]


async def test_failures_are_recorded_and_the_run_goes_on(tmp_path: Path) -> None:
    tasks = make_set(tmp_path)
    never = asyncio.Event()

    def behave(call: int, query: Query) -> object:
        if call <= 3:
            return [RetrievedHit(link("one"))]  # warm-up
        if (query.task, query.index) == ("a", 0):
            return RuntimeError("CANARY boom")
        if (query.task, query.index) == ("a", 1):
            return None  # the subclass below hangs instead
        return "not a list"

    class Mixed(Stub):
        async def search(self, caller: str, query: Query, limit: int) -> Sequence[RetrievedHit]:
            if len(self.calls) >= 3 and (query.task, query.index) == ("a", 1):
                self.calls.append((caller, query.text, limit))
                await never.wait()
            return await super().search(caller, query, limit)

    stub = Mixed(behave)
    run = await run_tasks(tasks, stub, timeout=0.05)
    by = {(q.task, q.index): q for q in run.queries}
    assert by[("a", 0)].failed
    assert by[("a", 0)].error == "RuntimeError"
    assert by[("a", 0)].links == ()
    assert by[("a", 1)].failed
    assert by[("a", 1)].error == "TimeoutError"
    assert by[("b", 0)].failed
    assert by[("b", 0)].error == "InvalidAnswer"
    assert "CANARY" not in dump_run(run).decode()


@pytest.mark.parametrize(
    "answer",
    [
        "text",
        {"a": 1},
        [RetrievedHit(link("x"))] * 11,
        [link("x")],
        [RetrievedHit(1)],  # type: ignore[arg-type]
        None,
    ],
)
async def test_invalid_answers_fail_the_query_not_the_run(tmp_path: Path, answer: object) -> None:
    write(tmp_path, "a", task_text("a"))
    stub = Stub(lambda call, query: answer)
    run = await run_tasks(load_tasks(tmp_path), stub)
    assert run.queries[0].failed
    assert run.queries[0].error == "InvalidAnswer"


async def test_tuple_answer_and_subclass_hit(tmp_path: Path) -> None:
    write(tmp_path, "a", task_text("a"))

    class Sub(RetrievedHit):
        pass

    ok = await run_tasks(load_tasks(tmp_path), Stub(lambda c, q: (RetrievedHit(link("x")),)))
    assert ok.queries[0].links == (link("x"),)
    bad = await run_tasks(load_tasks(tmp_path), Stub(lambda c, q: [Sub(link("x"))]))
    assert bad.queries[0].failed


async def test_cancellation_is_not_caught(tmp_path: Path) -> None:
    write(tmp_path, "a", task_text("a"))
    stub = Stub(lambda c, q: asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await run_tasks(load_tasks(tmp_path), stub)


def sample_run() -> RecordedRun:
    return RecordedRun(
        "synthetic-test",
        "0" * 64,
        (
            RecordedQuery("a", 0, (link("one"), "https://a.example.org/é"), 12, False),
            RecordedQuery("a", 1, (), 3, True, "TimeoutError"),
        ),
    )


def test_dump_load_round_trip() -> None:
    run = sample_run()
    data = dump_run(run)
    assert load_run(data) == run
    assert dump_run(load_run(data)) == data
    assert data.startswith(b'{"format":1,"corpus":"synthetic-test","task_set_digest"')


def mutate(edit: Callable[[dict[str, object]], None]) -> bytes:
    body = json.loads(dump_run(sample_run()))
    edit(body)
    return json.dumps(body).encode()


def queries(body: dict[str, object]) -> list[dict[str, object]]:
    found = body["queries"]
    assert isinstance(found, list)
    return found


@pytest.mark.parametrize(
    "edit",
    [
        lambda b: b.update(extra=1),
        lambda b: b.update(format=True),
        lambda b: b.update(format=2),
        lambda b: b.update(corpus=5),
        lambda b: b.update(task_set_digest="zz"),
        lambda b: queries(b)[0].update(extra=1),
        lambda b: queries(b)[0].update(links=["x"] * 11),
        lambda b: queries(b)[0].update(links="x"),
        lambda b: queries(b)[0].update(links=[1]),
        lambda b: queries(b)[0].update(millis=True),
        lambda b: queries(b)[0].update(millis=1.5),
        lambda b: queries(b)[0].update(millis=-1),
        lambda b: queries(b)[0].update(index=20),
        lambda b: queries(b)[0].update(failed=1),
        lambda b: queries(b)[1].update(error=None),
        lambda b: queries(b)[0].update(error="X"),
        lambda b: queries(b)[1].update(error="not a name"),
        lambda b: b.update(queries=[queries(b)[0]] * 20_001),
        lambda b: b.update(queries="x"),
    ],
)
def test_load_run_refuses(edit: Callable[[dict[str, object]], None]) -> None:
    with pytest.raises(InvalidRun):
        load_run(mutate(edit))


@pytest.mark.parametrize("data", [b"", b"\xff", b"[1]", b"{", b"null"])
def test_load_run_refuses_garbage(data: bytes) -> None:
    with pytest.raises(InvalidRun):
        load_run(data)


async def test_replay_retriever_answers_as_recorded(tmp_path: Path) -> None:
    tasks = make_set(tmp_path)
    first = await run_tasks(tasks, Stub(lambda c, q: [RetrievedHit(link(f"{q.task}{q.index}"))]))
    replayed = await run_tasks(tasks, ReplayRetriever(first))
    assert [q.links for q in replayed.queries] == [q.links for q in first.queries]
    with pytest.raises(LookupError):
        await ReplayRetriever(first).search("planner", Query("x", (), "zz", 0), 10)
