"""Zoekt is not asked about a repository the caller may not read, its list included, so that no
failure of it tells of one (M08-24 criterion 1). The engines are the real ones; only the answers of
Zoekt are changed. SYNTHETIC DATA ONLY.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from brain.search.search_errors import CodeIndexUnavailable
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, everything
from tests.search.leak.oracle import Asked, Function, ask
from tests.search.leak.test_failures import MARK, refused, timed_out
from tests.search.leak.world import file, note, page
from tests.search.support import BOB

pytestmark = pytest.mark.anyio

FUNCTIONS: tuple[Function, ...] = ("search", "code")


def _cut_short(counter: str) -> Callable[[], httpx.Response]:
    """A list that says it is not whole."""
    listed = c.listing({})
    listed["List"][counter] = 1
    return lambda: httpx.Response(200, json=listed)


# Every way that Zoekt gives no list to use.
NO_LIST: dict[str, Callable[[], httpx.Response]] = {
    "refused": refused,
    "time-out": timed_out,
    "503": lambda: httpx.Response(503, text=MARK),
    "no JSON": lambda: httpx.Response(200, text=f'{{"List": "{MARK}'),
    **{counter: _cut_short(counter) for counter in ("Crashes", "FilesSkipped", "ShardsSkipped")},
}


async def test_a_caller_without_a_repository_gets_the_answer_of_an_empty_index(both: Both) -> None:
    """The caller may read a page of the source, and none of its repositories."""
    source = await both.code.source()
    await note(both, source)
    mine = await page(both, source, "mine", WORD)
    await both.index(source)

    async def answers() -> dict[str, Asked]:
        found: dict[str, Asked] = {}
        for function in FUNCTIONS:
            found[function] = await ask(both, function, source)
            for name, answer in NO_LIST.items():
                transport = q.Tapped(lambda _, answer=answer: answer())  # type: ignore[misc]
                found[f"{function}, {name}"] = await ask(both, function, source, zoekt=transport)
        return found

    before = await answers()
    _, theirs = await file(both, source, 201, WORD, WORD, BOB)
    await both.index(source)
    await both.serve(theirs)
    assert await both.code.served(source) == {"r201": {theirs.snapshot}}
    for case, after in (await answers()).items():
        assert after.zoekt.exchanges == [], case
        assert after.value == before[case].value, case
        assert everything(after.value) == everything(before[case].value), case
        assert after.ids == ([mine] if case.startswith("search") else []), case
    # Whoever may read the repository does ask, and does meet the failure.
    with pytest.raises(CodeIndexUnavailable):
        await ask(both, "code", source, who=q.bob(), zoekt=q.Tapped(lambda _: refused()))
    assert theirs.name in (await ask(both, "code", source, who=q.bob())).listed()
