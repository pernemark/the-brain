"""A limit that is accepted (M08-7 criterion 11): the budget of candidates. SYNTHETIC DATA ONLY.

OpenSearch gives at most 200 candidates. When more documents than that still carry the caller's
old terms and rank first, a visible one can be missing until the index job has written the new
terms. The test asserts that nothing hidden is shown meanwhile, not that nothing is missing. The
other two accepted limits are not tested: the order of close scores depends on statistics that
hidden documents are part of (``test_matrix.py``), and a search takes longer the more hidden
candidates it verifies (measured in the pull request of M08-7).
"""

from __future__ import annotations

import pytest

from brain.search.document_query_policy import CANDIDATE_BUDGET
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, canary, everything, leaks
from tests.search.leak.oracle import Function, ask
from tests.search.leak.world import EMBEDDER, evidence, note
from tests.search.support import BOB, lines

pytestmark = pytest.mark.anyio

FUNCTIONS: tuple[Function, ...] = ("search", "documents")


async def test_a_full_budget_shows_nothing_hidden_and_ends_with_the_next_job(both: Both) -> None:
    source = await both.world.source()
    await note(both, source)
    # The last visible one matches so badly that every hidden document comes before it.
    for name, words in (("one", 2), ("two", 400)):
        await both.world.add(source, name, lines(f"{WORD} {'word ' * words}"))
    await both.index(source, embedder=EMBEDDER)
    before = {function: await ask(both, function, source) for function in FUNCTIONS}
    assert [len(asked.ids) for asked in before.values()] == [2, 2]

    # Each element is a document of its own: two do not fit in one.
    mark = canary("budget")
    text = f"{WORD} {WORD} {mark} "
    body = lines(*[text * (2100 // len(text)) for _ in range(CANDIDATE_BUDGET + 20)])
    hidden = await both.world.add(source, "hidden", body)
    await both.index(source, embedder=EMBEDDER)
    assert len(await both.world.of(hidden)) > CANDIDATE_BUDGET
    await evidence(both, [hidden], BOB)
    missing = 0
    for function, first in before.items():
        asked = await ask(both, function, source)
        assert leaks(everything(asked.value), [mark], [hidden]) == []
        assert {str(asset) for asset in asked.ids} <= {str(asset) for asset in first.ids}
        assert hidden in asked.offered()
        assert hidden not in asked.fetched()
        missing += len(first.ids) - len(asked.ids)
    assert missing > 0  # the limit is real: the budget was full

    await both.index(source, embedder=EMBEDDER)
    for function, first in before.items():
        asked = await ask(both, function, source)
        assert hidden not in asked.offered()
        assert asked.value == first.value
        assert everything(asked.value) == everything(first.value)
