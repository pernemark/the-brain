"""Two callers of one server (M10-8 criterion 5, decision 3): nothing of one reaches the other.
Real PostgreSQL, OpenSearch, Zoekt and S3. SYNTHETIC DATA ONLY.

``alice`` may see an item that ``carl`` may not. Every answer of a server that both use is compared,
whole, with the one of a server that has only seen that caller. Client name, JSON-RPC id and, in the
older mode, the session id that a client makes up are the same for both.
"""

from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from logging import LogRecord

import pytest

from tests.api.leak.marks import leaks, named
from tests.api.leak.oracle import ASKED, Watch, every_log
from tests.api.leak.surface import Answer, Question, Run, Surface
from tests.api.leak.target import EVERYONE, EXTRA, add_target, groups
from tests.api.leak.test_between_requests import CARL
from tests.api.leak.world import ApiLeakWorld
from tests.mcp.leak.surface import by, rpc, serving_mcp
from tests.mcp.support import LEGACY, MODES
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

SESSION = [("Mcp-Session-Id", "one-session-for-both")]
START = rpc(
    "initialize",
    protocolVersion=LEGACY,
    capabilities={},
    clientInfo={"name": "test", "version": "0"},
)
Key = tuple[Run, str, Question]
ASKING: ContextVar[Run | None] = ContextVar("asking", default=None)
"""Whose call a log record belongs to: a call and all that it starts run in a context of its own."""


def said(records: list[LogRecord], questions: list[Question]) -> str:
    """All that the records hold, without the ids that the questions name themselves."""
    text = "\n".join(f"{record.getMessage()} {record.__dict__!r}" for record in records)
    for question in questions:
        if question.item is not None:
            text = text.replace(str(question.item), ASKED)
    return text


async def ask(surface: Surface, run: Run, question: Question) -> Answer:
    ASKING.set(run)
    return await surface.ask(run, question)


async def alone(leak: ApiLeakWorld, asked: list[Question]) -> dict[Key, Answer]:
    """The answers of a server for each caller, who is the only one it has seen."""
    marks, found = await leak.marks(), {}
    for run in (EVERYONE, CARL):
        async with serving_mcp(leak.both, extra=SESSION) as own:
            groups(own, ALICE, EXTRA)
            for mode in MODES:
                with every_log() as log:
                    watch = Watch(by(own.mcp, "header", mode=mode), log)
                    watch.marks = marks if run == CARL else {}
                    for question in asked:
                        found[run, mode, question] = (await watch.ask(run, question)).answer
                shown = [mark for mark in marks if leaks(found[run, mode, asked[0]].text, [mark])]
                assert bool(shown) == (run == EVERYONE), (run, mode)
    return found


async def test_two_callers_of_one_server(leak: ApiLeakWorld) -> None:
    """Each question by one caller, then by the other, on one connection, in both orders; then 50
    calls of both callers and in both modes at the same moment."""
    target = await add_target(leak)
    every = target.questions
    # A search and the edges that show the item, one that does not, the item by its id.
    asked = [every[0], every[2], every[3], every[4], every[6]]
    expected = await alone(leak, asked)

    for turns in ((EVERYONE, CARL, EVERYONE), (CARL, EVERYONE, CARL)):
        async with serving_mcp(leak.both, socket=True, extra=SESSION) as app:
            groups(app, ALICE, EXTRA)
            with every_log() as log:
                for mode in MODES:
                    watch = Watch(by(app.mcp, "header", mode=mode), log)
                    if mode == LEGACY:
                        began = json.loads((await watch.ask(turns[0], START)).answer.body)
                        assert began["result"]["protocolVersion"] == LEGACY
                    for question in asked:
                        for run in turns:
                            answer = (await watch.ask(run, question)).answer
                            assert answer == expected[run, mode, question], (turns, mode, question)
            assert len(app.peers) == 1

    order: list[Key] = [
        ((EVERYONE, CARL)[n % 2], MODES[n % 3 == 0], asked[n // 2 % len(asked)]) for n in range(50)
    ]
    assert len({(run, mode) for run, mode, _ in order}) == 4
    # The hold bound is long: they wait for the few slots, each at most a quarter of it.
    async with serving_mcp(leak.both, extra=SESSION, api_run_timeout_seconds=120) as app:
        groups(app, ALICE, EXTRA)
        surfaces = {mode: by(app.mcp, "header", mode=mode) for mode in MODES}
        with every_log() as log:
            log.addFilter(lambda _: ASKING.get() != EVERYONE)
            answers = await asyncio.gather(
                *(ask(surfaces[mode], run, question) for run, mode, question in order)
            )
        records = log.take()
    # The records of the calls of ``carl``, and those that belong to no call.
    assert [record.name for record in records].count("brain.api") == 25
    assert named(said(records, asked), await leak.marks()) == []
    for key, answer in zip(order, answers, strict=True):
        assert answer == expected[key], key
