"""``GET /read/{id}`` beside a hidden item with the same bytes (M10-6 criteria 6 and 9, decision
4). Real PostgreSQL and S3, the real extract job. SYNTHETIC DATA ONLY.

Two items with the same content share its blob and its extraction. For every ``status``, an item
that the caller may see is asked for before and after another item with its bytes is stored,
extracted and kept from the caller: the answer is one and the same, and says nothing of the other,
nor that the bytes are known. The hidden item itself is the 404 in every form of the question.

One thing is no difference between the callers but in the store, and is left out: bytes that were
lost come back when anybody stores them again. So the lost blob is lost again here.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from uuid import uuid4

import pytest

from brain.api.read_store import MAX_SOURCE_BYTES
from brain.core.s3_content_store import S3ContentStore
from tests.api.item_support import FAKE, OTHERS, PLAIN, Item, ItemWorld, fake, item_world
from tests.api.leak.marks import Mark
from tests.api.leak.oracle import Watch, alike, every_log, missing
from tests.api.leak.surface import HttpSurface, Question, Run, read, related
from tests.api.leak.world import NEVER
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider
from tests.search.leak.canaries import canary

pytestmark = pytest.mark.anyio

ALICE, EVE = Run("alice"), Run("eve")
HTML = "text/html"
PAGE = b"<!doctype html><title>t</title><body><h1>One</h1><p>two words</p></body>"
DECK = fake("layout slides", "at slide=1", "text words", "at slide=2", "lost unreadable")


def report(word: str) -> bytes:
    """A document whose stored result is over 1 MiB, so that it is read from its parts (M10-15)."""
    lines = " ".join(f"{word}{n}" for n in range(30_000))
    pages = [f"at page={n}\ntext {n} {lines}" for n in range(1, 6)]
    return fake("layout paged", *pages, "at page=6", "lost unreadable")


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


Spoil = Callable[[ItemWorld, S3Env, Item], Awaitable[None]]


async def _result_key(w: ItemWorld, item: Item) -> str:
    rows = await w.extraction.rows(
        "SELECT e.result_hash FROM revision_extractions l JOIN extractions e "
        "ON e.id = l.extraction_id WHERE l.revision_id = %s",
        item.revision_id,
    )
    return str(rows[0][0])


async def _lose_result(w: ItemWorld, s3: S3Env, item: Item) -> None:
    s3.backdoor.overwrite(await _result_key(w, item), b"damaged")


async def _lose_part(w: ItemWorld, s3: S3Env, item: Item) -> None:
    rows = await w.extraction.rows(
        "SELECT p.part_hash FROM revision_extractions l JOIN extraction_parts p "
        "ON p.extraction_id = l.extraction_id WHERE l.revision_id = %s AND p.kind = 'text'",
        item.revision_id,
    )
    assert len(rows) > 10
    for (part,) in rows:
        s3.backdoor.overwrite(part, b"damaged")


async def _lose_source(w: ItemWorld, s3: S3Env, item: Item) -> None:
    del w
    s3.backdoor.overwrite(item.key, b"damaged")


@dataclass
class Status:
    """A visible item, the question, and the answer's ``status``."""

    status: str
    content: bytes
    media_type: str = PLAIN
    params: dict[str, str] = field(default_factory=dict)
    extract: bool = True
    # The type of the hidden item with the same bytes, which can be read.
    other: str = ""
    spoil: Spoil | None = None


STATUSES: dict[str, Status] = {
    "a whole text": Status("ok", b"one\n\ntwo\n"),
    "lines of a text": Status("ok", b"three\nfour\n", params={"range": "lines=2-9"}),
    "lines of a page": Status("ok", PAGE, HTML, {"range": "lines=1"}),
    "a whole page": Status("ok", PAGE, HTML),
    "a deck with a lost slide": Status("ok", DECK, FAKE),
    "a slide": Status("ok", DECK, FAKE, {"range": "slide=1"}),
    "an older revision": Status("ok", b"older\n", params={"revision": "older"}),
    "a revision that never existed": Status(
        "revision_unavailable", b"5\n", params={"revision": "x"}
    ),
    "a revision that was not fetched": Status(
        "revision_unavailable", b"6\n", params={"revision": "denied"}
    ),
    "not extracted": Status("not_ready", PAGE + b"7", HTML, extract=False),
    "a damaged result": Status("not_ready", PAGE + b"8", HTML, spoil=_lose_result),
    "a damaged source": Status("not_ready", b"9\n", spoil=_lose_source),
    "no extractor": Status("unreadable", b"10\n", "application/x-unknown", other=PLAIN),
    "a failed extraction": Status("unreadable", b"no fake input", FAKE, other=PLAIN),
    "not text": Status("unreadable", b"\x00\xff\xfe\x00\x01", other=PLAIN),
    "too large": Status("too_large", b"x" * (MAX_SOURCE_BYTES + 1)),
    "no such line": Status("no_such_range", b"11\n", params={"range": "lines=7"}),
    "no such slide": Status("no_such_range", DECK, FAKE, {"range": "slide=9"}),
    "a document in parts": Status("ok", report("whole"), FAKE, {"limit": "100000"}),
    "the last piece of one": Status(
        "ok", report("piece"), FAKE, {"revision": "current", "start": "1000000"}
    ),
    "a page of one": Status("ok", report("page"), FAKE, {"range": "page=3-6"}),
    "no such page of one": Status("no_such_range", report("none"), FAKE, {"range": "page=7"}),
    "a lost part": Status("not_ready", report("lost"), FAKE, spoil=_lose_part),
}
# The same items asked for their extracted text (M10-20). Where the source gives the answer without
# ``form``, the extraction of the same bytes gives it with it.
# The older revision was never extracted: the job ran when the newer one was the current one.
EXTRACTED_STATUS = {"an older revision": "not_ready"}
STATUSES |= {
    f"{name}, extracted": replace(
        case,
        status=EXTRACTED_STATUS.get(name, case.status),
        content=case.content + b" \n",
        params={**case.params, "form": "extracted"},
    )
    for name, case in list(STATUSES.items())
    if name
    in {
        "a whole text",
        "lines of a text",
        "lines of a page",
        "an older revision",
        "a revision that never existed",
        "a revision that was not fetched",
        "not extracted",
        "a damaged result",
        "no extractor",
        "no such line",
    }
}


async def test_every_status_beside_a_hidden_item_with_the_same_bytes(
    w: ItemWorld, s3_env: S3Env
) -> None:
    theirs = await w.new_source()
    items: dict[str, Item] = {}
    for name, case in STATUSES.items():
        for revision in ("older", "current"):
            items[name] = await w.item(name, case.content, case.media_type, revision=revision)
        await w.execute(
            "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, reason) "
            "VALUES (%s, 'denied', 'denied', 'denied')",
            items[name].asset,
        )
        if case.extract:
            await w.extract()
    # What is not extracted is in the source that the job does run for: so its link is taken away.
    for name in ("not extracted", "not extracted, extracted"):
        await w.execute(
            "DELETE FROM revision_extractions WHERE revision_id = %s", items[name].revision_id
        )

    questions = {name: read(items[name].asset, **case.params) for name, case in STATUSES.items()}
    for name, case in STATUSES.items():
        if case.spoil is not None:
            await case.spoil(w, s3_env, items[name])
    with every_log() as log:
        watch = Watch(HttpSurface(w.reads), log)
        asked = list(questions.values())
        before = await watch.all(ALICE, asked)
        for seen, (name, case) in zip(before, STATUSES.items(), strict=True):
            assert json.loads(seen.answer.body)["status"] == case.status, name

        marks: dict[Mark, str] = {}
        hidden: dict[str, Item] = {}
        for name, case in STATUSES.items():
            own = {role: canary(role) for role in ("title", "path", "revision", "id")}
            marks |= dict.fromkeys(own.values(), name)
            hidden[name] = await w.item(
                own["id"],
                case.content,
                case.other or case.media_type,
                revision=own["revision"],
                source=theirs,
                groups=(OTHERS,),
                title=own["title"],
                path=own["path"],
            )
            marks |= {hidden[name].asset: name, hidden[name].revision_id: name}
        await w.extract(theirs)
        for name, case in STATUSES.items():
            assert hidden[name].key == items[name].key  # one blob
            if case.spoil is not None:
                await case.spoil(w, s3_env, items[name])
        watch.marks = {}
        controls = await watch.all(EVE, [read(item.asset) for item in hidden.values()])
        for seen, item in zip(controls, hidden.values(), strict=True):
            body = json.loads(seen.answer.body)
            assert body["results"][0]["asset"] == str(item.asset)

        watch.marks = marks
        alike(before, await watch.all(ALICE, asked), asked)
        gets = len(w.store.gets)
        for item in hidden.values():
            for question in forms(item, hidden["a whole text"].revision):
                assert missing(await watch.ask(ALICE, question)), question
        assert len(w.store.gets) == gets, "the store is not asked for a hidden item"


def forms(item: Item, revision: str) -> list[Question]:
    places: list[dict[str, str]] = [{}, {"range": "lines=1"}, {"range": "slide=1"}]
    places += [{**place, "form": "extracted"} for place in places]
    named: list[dict[str, str]] = [{}, {"revision": item.revision}, {"revision": revision}]
    made = [read(item.asset, **place, **name) for place in places for name in named]
    later = [
        read(item.asset, revision=item.revision, start="1", **form)
        for form in ({}, {"form": "extracted"})
    ]
    return [*made, *later, related(item.asset)]


async def test_a_revision_named_by_a_hash_tells_no_known_blob(w: ItemWorld) -> None:
    """The revision of a file or a page is the hash of its bytes, so a caller can name the bytes
    of a hidden item. Asked of an item it may see, that is a revision like any other unknown one,
    also when both items have those bytes at the same revision."""
    theirs = await w.new_source()
    mine = await w.item("mine", b"mine\n")
    secret = b"hidden bytes\n"
    other = await w.item("other", secret, source=theirs, groups=(OTHERS,))
    label = f"sha256:{other.key}"
    await w.execute(
        "UPDATE asset_revisions SET source_revision = %s WHERE id = %s", label, other.revision_id
    )
    unknown = f"sha256:{'0' * 64}"
    with every_log() as log:
        watch = Watch(HttpSurface(w.reads), log)
        control = await watch.ask(EVE, read(other.asset, revision=label))
        assert json.loads(control.answer.body)["results"][0]["content"] == secret.decode()
        gets = len(w.store.gets)
        answers = [
            await watch.ask(ALICE, read(mine.asset, revision=revision))
            for revision in (label, other.key, unknown, uuid4().hex)
        ]
        assert {seen.answer for seen in answers} == {answers[2].answer}
        assert {seen.lines for seen in answers} == {answers[2].lines}
        assert json.loads(answers[0].answer.body)["status"] == "revision_unavailable"
        extracted = [
            await watch.ask(ALICE, read(mine.asset, revision=revision, form="extracted"))
            for revision in (label, other.key, unknown, uuid4().hex)
        ]
        assert {seen.answer for seen in extracted} == {answers[2].answer}
        for revision in (label, unknown):
            assert missing(
                await watch.ask(ALICE, read(other.asset, revision=revision, form="extracted"))
            )
            assert missing(await watch.ask(ALICE, read(other.asset, revision=revision)))
            assert missing(await watch.ask(ALICE, read(NEVER, revision=revision)))
        assert len(w.store.gets) == gets
