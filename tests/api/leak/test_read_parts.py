"""``GET /read/{id}`` tells nobody that a document is stored in parts, nor how large it is (M10-15
decision 4 and criterion 5). Real PostgreSQL and S3, the parts made by the real extract job.
SYNTHETIC DATA ONLY.

Hidden items of three kinds, one with parts, a small one and one over every bound without parts, and
an id that never existed are one 404, and the database is asked the same for the three. Of an item
that the caller may see, the answer, the headers, the log and the metrics are the same whether it
was read from its parts or whole.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest

from brain.api.request_metrics import RequestMetrics
from brain.core.s3_content_store import S3ContentStore
from tests.api.item_support import OTHERS, Item, ItemWorld, item_world
from tests.api.leak.marks import Mark, leaks
from tests.api.leak.oracle import Seen, Watch, alike, every_log, missing
from tests.api.leak.surface import HttpSurface, Question, Run, read
from tests.api.leak.world import NEVER
from tests.api.parts_support import (
    MIDDLE,
    WHOLE_UP_TO,
    forget,
    large,
    pages,
    parts,
    record,
    result_hash,
)
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio

ALICE, EVE = Run("alice"), Run("eve")


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


def questions(asset: UUID) -> list[Question]:
    """The whole, a piece, places that are there or not, each with a revision that is there, that
    is not, or none."""
    places: list[dict[str, str]] = [
        *({}, {"limit": "100000"}, {"range": "page=2"}, {"range": "page=2-300", "limit": "9"}),
        *({"range": "page=99999"}, {"range": "sheet=S!A1"}, {"range": "lines=1"}),
    ]
    pinned: list[dict[str, str]] = [
        *({"start": "0"}, {"start": "100000"}, {"start": "99999999"}),
        *({"start": "100", "range": "page=2-300"}, {"start": "0", "limit": "1"}),
    ]
    return [
        *[read(asset, **place) for place in places],
        *[read(asset, revision=name, **place) for name in ("v1", "no") for place in places],
        *[read(asset, revision=name, **more) for name in ("v1", "no") for more in pinned],
    ]


def metered(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """The labels of every request that the metrics count; the duration is left out."""
    counted: list[tuple[Any, ...]] = []
    real = RequestMetrics.request

    def request(self: RequestMetrics, *labels: Any) -> None:
        counted.append(labels[:-1])
        real(self, *labels)

    monkeypatch.setattr(RequestMetrics, "request", request)
    return counted


def silent(answers: list[Seen], *marks: str) -> None:
    """None of ``marks`` is in an answer or in what the platform logged. The client of the store
    names the key it asks for at its debug level, which is off; it does so for visible items only,
    as the marks of the hidden ones show."""
    for seen in answers:
        assert leaks(f"{seen.answer.text}\n{seen.lines!r}", marks) == []


async def test_a_hidden_document_is_one_404_whatever_is_stored_of_it(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5, with every parameter: the same bytes, headers and log lines, no request to the
    store, and the same statements one by one. Someone who may see them gets their text."""
    made: dict[str, Item] = {}
    for name, size in (("parts", MIDDLE), ("small", 900), ("over", WHOLE_UP_TO + 9)):
        document = pages(size, name) if size > 10_000 else pages(200_000, name)
        made[name] = await large(w, document, name=name, revision="v1", groups=(OTHERS,))
    await forget(w, made["over"])
    marks: dict[Mark, str] = {}
    for name, item in made.items():
        own = [h for kind in (await parts(w, item)).values() for h in kind]
        assert bool(own) == (name == "parts")
        marks |= dict.fromkeys([item.revision_id, await result_hash(w, item), item.key, *own], name)
    counted = metered(monkeypatch)
    with every_log() as log:
        watch = Watch(HttpSurface(w.reads), log)
        for name, item in made.items():
            body = json.loads((await watch.ask(EVE, read(item.asset))).answer.body)
            assert body["status"] == ("too_large" if name == "over" else "ok")
        watch.marks = marks
        w.store.gets.clear()
        sent = record(w)
        answers, statements = {}, {}
        for name, asset in ({n: i.asset for n, i in made.items()} | {"none": NEVER}).items():
            counted.clear()
            sent.clear()
            seen = await watch.all(ALICE, questions(asset), name)
            assert all(map(missing, seen)), name
            answers[name] = seen, list(counted)
            statements[name] = sent.of(asset)
            assert sent.tables() == set(), name
        assert w.store.gets == []
    asked = questions(NEVER)
    for name in made:
        alike(answers["none"][0], answers[name][0], asked)
        assert answers[name][1] == answers["none"][1]
        assert statements[name] == statements["parts"], name
    assert len(statements["parts"]) > len(asked)


async def test_an_answer_does_not_tell_that_it_came_from_parts(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5: read from the parts and read whole, every answer is the same bytes, headers, log
    lines and counted request, and none names a part, the result or its size."""
    document = pages(MIDDLE, failures=3)
    item = await large(w, document, revision="v1")
    own = [h for kind in (await parts(w, item)).values() for h in kind]
    whole = await result_hash(w, item)
    ((size,),) = await w.extraction.rows(
        "SELECT size FROM content_objects WHERE content_hash = %s", whole
    )
    counted = metered(monkeypatch)
    asked = questions(item.asset)
    with every_log() as log:
        watch = Watch(HttpSurface(w.reads), log)
        from_parts = await watch.all(ALICE, asked)
        assert set(w.store.gets) & {*own}
        assert whole not in w.store.gets
        labels = list(counted)
        counted.clear()
        w.store.gets.clear()
        await forget(w, item)
        read_whole = await watch.all(ALICE, asked)
        assert set(w.store.gets) == {whole}
    alike(read_whole, from_parts, asked)
    silent(from_parts, *own, whole, str(size))
    assert labels == counted
    states = {json.loads(seen.answer.body)["status"] for seen in from_parts}
    assert states == {"ok", "no_such_range", "revision_unavailable"}


@pytest.mark.parametrize("spoilt", ["a row", "a blob"])
async def test_a_spoilt_set_is_told_to_no_caller(w: ItemWorld, s3_env: S3Env, spoilt: str) -> None:
    """The error names no hash, no kind and no number of a part, in the answer or in a log line."""
    item = await large(w, pages(MIDDLE))
    first = (await parts(w, item))["text"][0]
    if spoilt == "a row":
        await w.execute("DELETE FROM extraction_parts WHERE part_hash = %s", first)
    else:
        s3_env.backdoor.overwrite(first, b"damaged")
    with every_log() as log:
        watch = Watch(HttpSurface(w.reads), log)
        seen = await watch.ask(ALICE, read(item.asset))
    silent([seen], first, "extraction_part", "text part")
    body = json.loads(seen.answer.body)
    assert body["status"] == "not_ready"
    assert body["results"][0]["content"] is None
    assert body["missing"] == []
