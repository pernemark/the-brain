"""A hidden file beside a visible one (M08-7 criterion 4, decision 4; M08-5 criterion 15).
SYNTHETIC DATA ONLY.

One file the caller may not read takes its whole repository out of code search. That signal is
accepted (M08-5, third amendment). It must stay the only one: the answer is the one given while
Zoekt does not hold the repository, whatever the hidden file's path, text and size, and whatever
hides it. Zoekt is not asked about the repository, so what it would read of it costs no time.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import partial

import pytest

from tests.search import query_support as q
from tests.search.code_bulk import delete, respool, shard
from tests.search.code_support import repository_name
from tests.search.combined_support import Both
from tests.search.leak.canaries import canary, everything, leaks
from tests.search.leak.oracle import Function, ask
from tests.search.leak.world import STALE, evidence, note
from tests.search.support import ALICE, BOB, lines

pytestmark = pytest.mark.anyio

TEXTS = ("needle", "0,0", ",")
MINE = b"the needle, 0,0 , and more\n"
HEAVY = b"0," * 524_287  # 1 MiB
# The hidden file's path and text, by what it matches.
FILES = {
    "text": ("h/{mark}.txt", b"needle 0,0 , {mark}\n"),
    "nothing": ("h/{mark}.txt", b"other words {mark}\n"),
    "path": ("needle/0,0/{mark}.txt", b"other words\n"),
    "size": ("h/{mark}.txt", HEAVY),
}
FUNCTIONS: tuple[Function, ...] = ("search", "code")


async def test_the_answer_is_that_without_the_repository(both: Both) -> None:
    source = await both.code.source()
    await note(both, source)
    mine = await shard(both.code, source, 101, {"mine.txt": MINE}, {"mine.txt"})
    asset = mine.assets["mine.txt"]
    await both.document(asset, lines(MINE.decode()))
    await both.index(source)
    other = await both.files(source, 102, {"other.txt": b"a needle and 0,0\n"})
    await both.serve(mine, other)
    whole = await ask(both, "code", source, text="needle")
    assert set(whole.ids) == {asset, other.assets["other.txt"]}
    # Zoekt without the first repository, whose visible file the documents still find.
    (both.code.spool / f"{mine.name}.delete").touch()
    await both.serve(other)
    without = {
        (function, text): await ask(both, function, source, text=text, embedder=None)
        for function in FUNCTIONS
        for text in TEXTS
    }
    for text in TEXTS:
        assert set(without["search", text].ids) == {asset, other.assets["other.txt"]}
        assert without["code", text].ids == [other.assets["other.txt"]]

    for case, (path, body) in FILES.items():
        mark = canary("beside")
        path, content = path.format(mark=mark), body.replace(b"{mark}", mark.encode())
        hidden = await both.code.add(source, 101, path.encode(), content)
        snapshot = await respool(both.code, source, 101, {"mine.txt": MINE, path: content})
        await both.code.until(source, {"r101": snapshot, "r102": other.snapshot})
        seen = await ask(both, "search", source, embedder=None, text="needle")
        assert len(seen.code_queries()) > 1  # asked, while every file may be read
        assert repository_name(source, 101) in seen.code_queries()[0]
        assert (hidden in seen.ids) is (case in ("text", "path"))

        states: dict[str, Callable[[], Awaitable[None]]] = {
            "not granted": partial(evidence, both, [hidden], BOB),
            "stale": partial(evidence, both, [hidden], ALICE, age=STALE),
            "deleted": partial(delete, both.code, [hidden]),
        }
        for state, hide in states.items():
            if state == "deleted":  # and so hidden for no other reason
                await evidence(both, [hidden], ALICE, age=timedelta())
                again = await ask(both, "code", source, text="needle")
                assert repository_name(source, 101) in again.code_queries()[0]
            await hide()
            assert (await both.code.served(source))["r101"] == {snapshot}
            for (function, text), first in without.items():
                where = f"{case}, {state}, {function}, {text}"
                asked = await ask(both, function, source, text=text, embedder=None)
                assert asked.value == first.value, where
                assert everything(asked.value) == everything(first.value), where
                assert leaks(everything(asked.value), [mark], [hidden]) == [], where
                # Zoekt is asked whether it serves the repository only while the catalog keeps an
                # earlier snapshot that may be read in full (M08-24): the first one, without any
                # hidden file, until the second case takes its place.
                kept = {snapshot} if case == next(iter(FILES)) else None
                assert asked.listed().get(mine.name) == kept, where
                assert not any(mine.name in query for query in asked.code_queries()), where
                assert not any(snapshot in query for query in asked.code_queries()), where


async def test_heavy_hidden_files_elsewhere_are_not_read(both: Both) -> None:
    """In a repository of their own they change nothing at all, and Zoekt loads no more content
    than the repositories asked hold."""
    source = await both.code.source()
    await note(both, source)
    files = {"mine.txt": MINE, "z.txt": b"0,0 again\n"}
    mine = await both.files(source, 101, files, documents=True)
    await both.index(source)
    await both.serve(mine)
    before = {
        (function, text): await ask(both, function, source, text=text)
        for function in FUNCTIONS
        for text in TEXTS
    }
    heavy = {f"needle/{canary('heavy')}/{n}.txt": HEAVY for n in range(6)}
    theirs = await both.files(source, 102, heavy, shown=set())
    await both.serve(mine, theirs)
    assert (await both.code.served(source))["r102"] == {theirs.snapshot}
    size = sum(map(len, files.values()))

    def loaded(asked: q.Tapped) -> int:
        done = asked.of("/api/search")
        return max(int(one.answer["Result"]["ContentBytesLoaded"]) for one in done)

    for (function, text), first in before.items():
        asked = await ask(both, function, source, text=text)
        assert everything(asked.value) == everything(first.value), text
        assert asked.value == first.value, text
        assert set(asked.listed()) == {mine.name}
        assert not any(theirs.name in query for query in asked.code_queries())
        assert loaded(asked.zoekt) <= size, text
    # The one who may read them does have Zoekt read them.
    found = await ask(both, "code", source, text="0,0", who=q.bob(), limit=1)
    assert found.value.more
    assert loaded(found.zoekt) > size
