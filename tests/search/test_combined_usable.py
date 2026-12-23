"""``combined_search.search`` with ``usable`` (M10-3 decision 3), on real OpenSearch and Zoekt.
Synthetic data only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.permissions.revision_facts import RevisionFacts
from brain.search import combined_search
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from tests.search import query_support as q
from tests.search.combined_support import Both, ids, line_requests

pytestmark = pytest.mark.anyio


async def test_an_unusable_hit_is_dropped_before_the_count_and_its_lines(both: Both) -> None:
    repo = await both.code.source()
    names = ["a1.py", "a2.py", "a3.py", "b1.py", "b2.py", "b3.py"]
    made = await both.files(repo, 1, dict.fromkeys(names, b"needle\n"))
    hidden = await both.files(repo, 2, {"c.py": b"needle\n"}, shown=set())
    await both.serve(made, hidden)
    seen: list[RevisionFacts] = []

    def usable(facts: RevisionFacts) -> bool:
        seen.append(facts)
        return not facts.asset.path.removeprefix("acme/widgets/").startswith("a")

    tapped = q.Tapped()
    opensearch = OpenSearchClient(both.world.settings)
    zoekt = ZoektClient(both.code.settings(), tapped)

    async def search(limit: int, **values: Any) -> Any:
        async with both.world.connect() as conn:
            return await combined_search.search(
                conn,
                q.alice(),
                q.scope(q.alice(), repo),
                "needle",
                limit=limit,
                freshness=q.DAY,
                documents=opensearch,
                alias=both.world.alias,
                embedder=None,
                code=zoekt,
                **values,
            )

    try:
        plain = await search(2)
        assert ids(plain) == [made.assets["a1.py"], made.assets["a2.py"]]
        tapped.exchanges.clear()
        found = await search(1, usable=usable)
        assert (ids(found), found.more) == ([made.assets["b1.py"]], True)
        assert len(line_requests(tapped)) == 2  # b1 and, for ``more``, b2
        two = await search(2, usable=usable)
        assert (ids(two), two.more) == ([made.assets["b1.py"], made.assets["b2.py"]], True)
        three = await search(3, usable=usable)
        assert (len(three.hits), three.more) == (3, False)
        assert hidden.assets["c.py"] not in {facts.asset.id for facts in seen}
        assert seen
    finally:
        await opensearch.aclose()
        await zoekt.aclose()
