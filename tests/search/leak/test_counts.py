"""Counts and positions tell nothing of hidden matches (M08-7 criterion 5). SYNTHETIC DATA ONLY."""

from __future__ import annotations

from uuid import UUID

import pytest

from brain.testing.fake_embedder import lexical_vector
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, canary, everything, leaks
from tests.search.leak.oracle import NOTHING, Function, ask
from tests.search.leak.world import EMBEDDER, describe, evidence, file, note, page
from tests.search.support import BOB

pytestmark = pytest.mark.anyio

FUNCTIONS: tuple[Function, ...] = ("search", "documents", "code")
HIDDEN_WORD, NO_WORD = "wildebeest", "quagga"


async def test_sixty_hidden_matches_change_no_count(both: Both) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    for source in (pages, repo):
        await note(both, source)
    # Each visible item matches less well than the one before it, in title, body and length of the
    # path alike: the order of close scores may depend on hidden documents (decision 3).
    apart, _ = _words()
    mine: list[UUID] = []
    code = []
    for number in range(1, 6):
        path, body = f"{'x' * number}.txt", " ".join([WORD, *[apart] * 4 * number])
        if number % 2:
            asset, made = await file(both, repo, 100 + number, path, body)
            code.append(made)
        else:
            asset = await page(both, pages, path, body)
        await describe(
            both, asset, " ".join([WORD, *["more"] * 2 * number]), "https://example.test/"
        )
        mine.append(asset)
    await both.index(pages, repo, embedder=EMBEDDER)
    await both.serve(*code)
    # The visible matches of each function: all but one of them, and exactly them, are limits.
    count = {"search": 5, "documents": 5, "code": 3}
    cases = [
        (function, embedder, limit)
        for function in FUNCTIONS
        for embedder in (EMBEDDER, None)
        for limit in (1, count[function] - 1, count[function], 50)
    ]
    before = {
        case: await ask(both, case[0], pages, repo, embedder=case[1], limit=case[2])
        for case in cases
    }
    for (function, _, limit), asked in before.items():
        shown = min(limit, count[function])
        assert (len(asked.ids), asked.value.more) == (shown, limit < count[function])
    assert before["documents", EMBEDDER, 50].ids == mine

    mark = canary("counted")
    files = {
        f"{mark}/{HIDDEN_WORD}/{n}/{WORD}": f"{WORD} {WORD} {WORD}\n".encode() for n in range(60)
    }
    theirs = await both.files(repo, 201, files, documents=True)
    hidden = list(theirs.assets.values())
    await both.world.execute("UPDATE assets SET title = %s WHERE id = ANY(%s)", WORD, hidden)
    await both.index(pages, repo, embedder=EMBEDDER)
    await both.serve(*code, theirs)
    for function in FUNCTIONS:  # while they may be seen, all 60 match, before any other
        asked = await ask(both, function, pages, repo)
        assert set(asked.ids) <= set(hidden), function
        assert asked.value.more, function
    await evidence(both, hidden, BOB)

    for case, first in before.items():
        function, embedder, limit = case
        asked = await ask(both, function, pages, repo, embedder=embedder, limit=limit)
        assert everything(asked.value) == everything(first.value), case
        assert asked.value == first.value, case
        assert leaks(everything(asked.value), [mark], hidden) == [], case
        if function != "code":
            assert set(hidden) <= asked.offered()

    # A text only hidden items hold is a text no item holds.
    for function in FUNCTIONS:
        only = await ask(both, function, pages, repo, text=HIDDEN_WORD, embedder=None)
        none = await ask(both, function, pages, repo, text=NO_WORD, embedder=None)
        assert everything(only.value) == everything(none.value)
        assert only.value.hits == ()
        if function == "search":
            assert only.value == NOTHING
        if function != "code":
            assert only.offered() == set(hidden)
            assert only.fetched() == set()


def _vector(word: str) -> tuple[float, ...]:
    return lexical_vector(word, EMBEDDER.space.dimension)


def _words() -> tuple[str, str]:
    """A word whose part of the fake embedder's vector is apart from that of the searched word,
    and two words whose parts are opposite: any number of the pair makes a text long and leaves
    its vector as it is."""
    words = [f"filler{n}" for n in range(200)]
    place = [value != 0 for value in _vector(WORD)]
    apart = next(word for word in words if [value != 0 for value in _vector(word)] != place)
    for one in words:
        opposite = tuple(-value for value in _vector(one))
        for other in words:
            if _vector(other) == opposite:
                return apart, f"{one} {other}"
    raise AssertionError("no such pair")


async def test_a_hidden_document_moves_no_visible_one(both: Both) -> None:
    """The order comes from two lists of ranks. Forty hidden pages are the nearest by vector and
    the last by keyword: were they ranked too, two visible ones would change places."""
    source = await both.world.source()
    await note(both, source)
    apart, pair = _words()
    one = await page(both, source, WORD, f"{WORD} {apart} {apart} {apart}", title=WORD)
    two = await page(both, source, "two", f"{f'{WORD} ' * 4}{apart}", title=f"of {WORD} and more")
    three = await page(both, source, "three", f"{WORD} {WORD} {apart} {f'{pair} ' * 20}")
    await both.index(source, embedder=EMBEDDER)
    before = {f: await ask(both, f, source) for f in FUNCTIONS[:2]}

    async def ranks() -> list[list[UUID]]:
        """The visible pages in OpenSearch's two lists: by keyword and by vector."""
        asked = await ask(both, "documents", source)
        return [
            [UUID(hit["_source"]["asset_id"]) for hit in done.answer["hits"]["hits"]]
            for done in asked.opensearch.searches
        ]

    assert await ranks() == [[one, two, three], [two, three, one]]
    for asked in before.values():
        assert asked.ids == [two, one, three]  # 1/62 + 1/61 before 1/61 + 1/63

    far = f"{WORD} {f'{pair} ' * 180}"
    hidden = [await page(both, source, f"h{n}", far) for n in range(40)]
    await both.index(source, embedder=EMBEDDER)
    await evidence(both, hidden, BOB)
    keyword, vector = await ranks()
    assert keyword[:3] == [one, two, three]
    assert set(vector[:40]) == set(hidden)
    assert vector[40:] == [two, three, one]
    # Ranked with them, ``one`` would have 1/61 + 1/103, more than 1/62 + 1/101 of ``two``.
    for function, first in before.items():
        found = await ask(both, function, source)
        assert found.ids == [two, one, three]
        assert found.value == first.value, function
