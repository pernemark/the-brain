"""The word bound of the keyword request and a multi-get on an index that is gone, against the
real node (M08-6 criteria 10 and 11). Synthetic data only.
"""

from __future__ import annotations

import httpx
import pytest

from brain.search import document_query_policy as policy
from brain.search.search_errors import IndexUnavailable
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import query_support as q
from tests.search.support import World, lines


def words(count: int) -> str:
    """``count`` distinct words of two letters, or three: 256 of them are within 512 characters."""
    letters = "abcdefghij"
    made = [a + b for a in letters for b in letters]
    made += [a + b for a in "klmnopqrstuvwxyz" for b in letters]
    return " ".join(made[:count])


def ideographs(count: int) -> str:
    return "".join(chr(0x4E00 + number) for number in range(count))


REFUSED_WITHOUT_A_BOUND = {
    "128 words": words(128),
    "256 words": words(256)[:512],
    "512 ideographs": ideographs(512),
    "256 one-letter words": " ".join(["a"] * 256),
    "words joined by commas": ",".join(["a"] * 256),
    "words joined by marks": "-".join(["a"] * 256),
    "mixed scripts": "".join(f"a{chr(0x4E00 + n)}ア한ก " for n in range(80))[:512],
    "one long word": "needle " + ideographs(505),
    "emoji": "\U0001f600" * 512,
    "newer letters and marks": "a\u0870a\u1aa0 \u0898" * 70,
}


@pytest.mark.anyio
async def test_no_accepted_text_is_refused_by_the_node(world: World) -> None:
    source = await world.source()
    await world.add(source, "a.md", lines("needle aa ab " + ideographs(20)))
    await world.run(source)
    await q.publish(world)
    for name, text in REFUSED_WITHOUT_A_BOUND.items():
        assert policy.accepts(text), name
        assert policy.keyword_text(text) != text, name
        tap = q.Tapped()
        await q.find(world, text, source, transport=tap)
        assert tap.searches[0].answer["_shards"]["failed"] == 0, name


@pytest.mark.parametrize("text", [words(127), ideographs(254), "needle", " a  b "])
def test_a_text_within_the_bound_is_sent_whole(text: str) -> None:
    assert policy.keyword_text(text) == text


@pytest.mark.anyio
async def test_the_texts_at_the_measured_limit_are_searched_whole(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a.md", lines(words(127) + " " + ideographs(254)))
    await world.run(source)
    await q.publish(world)
    for text in (words(127), ideographs(254)):
        tap = q.Tapped()
        assert q.ids(await q.find(world, text, source, transport=tap)) == [asset]
        assert text.encode() in tap.searches[0].sent


def test_the_cut_is_the_longest_start_between_words() -> None:
    text = words(200)[:512]
    assert policy.keyword_text(text) == words(127)
    # A word that is too long by itself is cut between its characters.
    long = "needle " + ideographs(505)
    assert long.startswith(policy.keyword_text(long))
    assert policy.keyword_text(long) == "needle " + ideographs(252)
    assert policy.keyword_text(ideographs(512)) == ideographs(254)
    # A word that would fit by itself is not cut.
    short = words(100) + " " + ideographs(100)
    assert policy.keyword_text(short) == words(100)


@pytest.mark.anyio
async def test_the_embedder_receives_the_whole_text(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a.md", lines("needle"))
    embedder = FakeEmbedder(8)
    await world.run(source, embedder)
    await q.publish(world, embedder.space)
    seen: list[str] = []
    real = embedder.embed_batch

    async def recorded(texts: tuple[str, ...], purpose: str) -> tuple[tuple[float, ...], ...]:
        seen.extend(texts)
        return await real(texts, purpose)

    monkeypatch.setattr(embedder, "embed_batch", recorded)
    text = words(200)[:512]
    await q.find(world, text, source, embedder=embedder)
    assert seen == [text]


class Deleted(httpx.AsyncBaseTransport):
    """The real transport, deleting the index before the multi-get reaches it."""

    def __init__(self, world: World, index: str) -> None:
        self.inner, self.world, self.index = httpx.AsyncHTTPTransport(), world, index

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_mget"):
            gone = await self.world.call("DELETE", f"/{self.index}")
            assert gone.status_code == 200, gone.text
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.mark.anyio
async def test_an_index_deleted_between_the_requests_is_unavailable(world: World) -> None:
    source = await world.source()
    await world.add(source, "a.md", lines("needle"))
    await world.run(source)
    index = await q.publish(world)
    with pytest.raises(IndexUnavailable) as caught:
        await q.find(world, "needle", source, transport=Deleted(world, index))
    assert str(caught.value) == IndexUnavailable.text
