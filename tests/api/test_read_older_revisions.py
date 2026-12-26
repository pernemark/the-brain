"""An older text only for those who could read it, through ``GET /read`` (M10-17 criteria 4 and 10;
criterion 1 with every real connector is in ``tests/connectors/*/test_older_revisions.py``).

Real PostgreSQL and S3, the parts made by the real ``extract`` job. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from brain.core.s3_content_store import S3ContentStore
from tests.api.item_support import FAKE, OTHERS, READERS, Item, ItemWorld, checked, item_world
from tests.api.parts_support import LIMIT, WHOLE_UP_TO, large, pages, recorded, text_of
from tests.api.read_support import NOT_FOUND_BODY
from tests.api.run_support import raw
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio

DECISION = "permission_evidence e ON"  # of ``evaluator.decide``, as in ``test_frozen_path``


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


@pytest.mark.parametrize("change", ["a new text", "the rights alone", "both"])
async def test_a_reader_of_before_reads_a_long_text_to_its_end(w: ItemWorld, change: str) -> None:
    """4: alice reads it piece by piece; between the second and the third piece the item gets
    another text, and eve is let in. Alice reads on to the end. Eve does not get a piece of it
    unless she was let in while it was still the text."""
    document = pages(WHOLE_UP_TO + 1)
    item = await large(w, document, name="long")
    text, held = text_of(document), ""
    sent: dict[str, str] = {}
    pieces = 0
    while True:
        body = await w.body(item, limit=str(LIMIT), **sent)
        assert body["status"] == "ok"
        (result,) = body["results"]
        held += result["content"]
        pieces += 1
        if body["next"] is None:
            break
        sent = {"revision": result["citation"]["revision"], "start": str(body["next"])}
        if pieces == 2:
            assert (await w.get(item.asset, "eve", **sent)).status_code == 404
            if change == "a new text":
                await w.item("long", b"short", FAKE, groups=(READERS,))
            elif change == "both":
                await w.item("long", b"short", FAKE, groups=(READERS, OTHERS))
            else:
                await w.grant(item.asset, READERS, OTHERS)
                await w.item("long", b"short", FAKE, groups=(READERS, OTHERS))
            eve = await w.get(item.asset, "eve", **sent)
            if change == "a new text":
                assert (eve.status_code, eve.content) == (404, NOT_FOUND_BODY)
            else:
                got = checked(eve)["status"]
                assert got == ("revision_unavailable" if change == "both" else "ok")
    assert held == text
    assert pieces > 2


async def test_a_refusal_is_the_answer_for_a_revision_that_never_existed(w: ItemWorld) -> None:
    """1 and 3: byte for byte, with a place, a start and a limit too, and nothing is asked of the
    store. Mutation: an answer of its own."""
    old = await w.item("a", b"old\n", revision="v1")
    await w.item("a", b"new\n", revision="v2", groups=(READERS, OTHERS))
    for params in ({}, {"range": "lines=1"}, {"start": "1", "limit": "2"}):
        refused = await w.get(old.asset, "eve", revision="v1", **params)
        assert checked(refused)["status"] == "revision_unavailable"
        assert raw(refused) == raw(await w.get(old.asset, "eve", revision="v0", **params))
    assert w.store.gets == []
    assert await w.text(old, revision="v1") == "old\n"
    assert checked(await w.get(old.asset, "eve"))["status"] == "ok"


@pytest.mark.parametrize("name", ["the cited", "the current"])
async def test_a_change_between_the_two_statements_of_a_request(w: ItemWorld, name: str) -> None:
    """10: new text and new rights are committed after the request read the revision and before it
    decides. It is answered from its one snapshot: eve gets the 404 of before the change, and never
    the text of before. Mutation: the reads of a run without one snapshot."""
    old: Item = await w.item("a", b"old\n", revision="v1")
    done: list[str] = []

    async def before(statement: str) -> None:
        if DECISION in statement and not done:
            done.append(statement)
            await w.item("a", b"new\n", revision="v2", groups=(OTHERS,))

    w.factory.inner, sent = recorded(w.extraction.connect.url, before)
    during = await w.get(old.asset, "eve", **({"revision": "v1"} if name == "the cited" else {}))

    assert len(done) == 1
    assert "asset_revisions" in "".join(text for text, _ in sent.statements)
    assert (during.status_code, during.content) == (404, NOT_FOUND_BODY)
    assert w.store.gets == []
    after = await w.get(old.asset, "eve", revision="v1")
    assert checked(after)["status"] == "revision_unavailable"
