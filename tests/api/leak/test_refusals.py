"""A refusal is one answer (M10-6 criterion 3): the same bytes whatever hidden thing was asked for,
and no more work for it than for what never existed. Real PostgreSQL, OpenSearch, Zoekt and S3.
SYNTHETIC DATA ONLY.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from brain.core import service_identities
from tests.api.leak.oracle import Seen, Watch, every_log, missing
from tests.api.leak.surface import Question, Run, read, related, search
from tests.api.leak.target import EVERYONE, EXTRA, SERVED, add_target, groups
from tests.api.leak.world import NEVER, SERVICE, ApiLeakWorld, App, serving
from tests.api.limit_support import TOO_MANY_BODY
from tests.api.read_support import INVALID_REQUEST_BODY
from tests.api.run_support import (
    FORBIDDEN_BODY,
    INVALID_SOURCES_BODY,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    connections_to,
)
from tests.search.leak.canaries import WORD
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

NO_WORD = "quagga"
Asked = Callable[[UUID, str], list[Question]]


def asked_of(asset: UUID, text: str) -> list[Question]:
    """The same questions, of one item and with one text."""
    return [
        search(text),
        search(text, limit="50"),
        related(asset),
        related(asset, depth="3", types="links_to"),
        read(asset),
        read(asset, range="lines=1"),
        read(asset, revision="old"),
        read(asset, revision="skipped", start="0"),
    ]


def malformed(asset: UUID, text: str) -> list[Question]:
    return [
        search(text, limit="0"),
        search(text, asset=str(asset)),
        search(text, limit="x"),
        related(asset, depth="4"),
        related(asset, types="no_such"),
        read(asset, range="lines=0"),
        read(asset, start="-1"),
        read(asset, query=text),
    ]


async def test_every_refusal_is_one_answer(leak: ApiLeakWorld, app: App) -> None:
    target = await add_target(leak)
    hidden, visible, secret = target.asset, leak.visible[0], target.item.item.marks["body"]
    ((revision,),) = await leak.both.world.rows(
        "SELECT source_revision FROM asset_revisions r JOIN assets a "
        "ON a.current_revision_id = r.id WHERE a.id = %s",
        hidden,
    )
    things = ((visible, WORD), (hidden, secret), (NEVER, NO_WORD))
    with every_log() as log:
        watch = Watch(app.surface, log)
        groups(app, ALICE, EXTRA)
        control = await watch.ask(EVERYONE, search(secret))
        assert results(control)[0] == str(hidden)
        groups(app, ALICE)
        # Without the text that the caller asks for: the clients of the engines may log it.
        marks = {mark: name for mark, name in (await leak.marks()).items() if mark != secret}
        watch.marks = marks

        # 404, and a search for what only the hidden item holds: the same work as for nothing.
        everything = frozenset(map(str, leak.visible))
        wanted = [*asked_of(hidden, secret), read(hidden, revision=str(revision))]
        never = [*asked_of(NEVER, NO_WORD), read(NEVER, revision=str(revision))]
        for one, other in zip(wanted, never, strict=True):
            seen, spent = [], []
            for question in (one, other):
                before = app.spent()
                seen.append(await watch.ask(EVERYONE, question))
                spent.append(tuple(b - a for a, b in zip(before, app.spent(), strict=True)))
            assert spent[0] == spent[1], one
            if one.operation == "search":
                # The vectors of two texts have the visible items in two orders.
                assert {frozenset(results(each)) for each in seen} == {everything}, one
            else:
                assert seen[0] == seen[1], one
                assert (missing(seen[0]), spent[0]) == (True, (1, 0, 0)), one
        for text in ("not-an-id", f"{hidden}0", str(hidden)[:-1]):
            for question in (read(text), related(text)):
                assert missing(await watch.ask(EVERYONE, question)), text

        async def one_answer(run: Run, status: int, body: bytes, asked: Asked = asked_of) -> None:
            """The same for a visible, a hidden and a missing item and their texts, on every
            route, with no request to an engine or the store."""
            spent = app.spent()[1:]
            answers = [await watch.all(run, asked(*thing)) for thing in things]
            for each in answers:
                assert {(s.answer.status, s.answer.body) for s in each} == {(status, body)}
                assert each == answers[0], (run, status)
            assert app.spent()[1:] == spent

        borrowed = app.factory.borrowed
        nobody = replace(EVERYONE, credential="no-such")
        # By the form of the request alone, whoever asks.
        await one_answer(EVERYONE, 400, INVALID_REQUEST_BODY, malformed)
        await one_answer(nobody, 400, INVALID_REQUEST_BODY, malformed)
        await one_answer(replace(EVERYONE, sources="not-an-id"), 400, INVALID_SOURCES_BODY)
        await one_answer(nobody, 401, UNAUTHORIZED_BODY)
        assert app.factory.borrowed == borrowed
        async with leak.both.world.connect() as conn:
            assert await service_identities.set_enabled(conn, SERVICE, False)
        await one_answer(SERVED, 403, FORBIDDEN_BODY)
        await one_answer(replace(SERVED, who="unknown"), 403, FORBIDDEN_BODY)
        app.reads.configure(connections=connections_to("host=127.0.0.1 port=1 connect_timeout=1"))
        await one_answer(EVERYONE, 503, UNAVAILABLE_BODY)

    slow: dict[str, Any] = {"api_rate_limit_burst": 1, "api_rate_limit_per_second": 0.001}
    async with serving(leak.both, **slow) as limited:
        with every_log() as log:
            watch = Watch(limited.surface, log)
            watch.marks = marks
            assert (await watch.ask(EVERYONE, read(visible))).answer.status == 200
            for thing in things:
                for seen_now in await watch.all(EVERYONE, asked_of(*thing)):
                    limits(seen_now)


def results(seen: Seen) -> list[str]:
    return [result["asset"] for result in json.loads(seen.answer.body)["results"]]


def limits(seen: Seen) -> None:
    """The 429. The wait is the clock's alone."""
    assert (seen.answer.status, seen.answer.body) == (429, TOO_MANY_BODY)
    assert 900 <= int(dict(seen.answer.headers)[b"retry-after"]) <= 1000
