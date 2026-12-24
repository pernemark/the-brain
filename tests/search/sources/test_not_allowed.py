"""No unauthorised results (``docs/work/M08-8.md`` decision 8, criterion 6, amendment 2026-12-24).

Each source type but web holds an item that answers a question as well and that the first asker may
not see, by the source's own means: a page restriction, an issue security level, a private
repository, a file mode. A web source has no such means: its page one reader may not see is in a
second web source, outside the source scope of one service identity. Synthetic data only.
"""

from __future__ import annotations

import pytest

from tests.search.sources.corpus import ITEMS
from tests.search.sources.questions import NOT_ALLOWED, QUESTIONS, WEB_QUESTION
from tests.search.sources.world import SERVICES, World

pytestmark = pytest.mark.anyio

TEXTS = {question.key: question.text for question in QUESTIONS}


@pytest.mark.parametrize("vectors", [False, True], ids=["keywords", "vectors"])
@pytest.mark.parametrize("hidden", NOT_ALLOWED)
async def test_what_the_source_hides_is_never_returned(
    sources_world: World, hidden: str, vectors: bool
) -> None:
    world = sources_world
    keys = await world.keys()
    text = TEXTS[NOT_ALLOWED[hidden]]
    first = await world.ask(text, world.user(), vectors=vectors)
    second = await world.ask(text, world.user(second=True), vectors=vectors)
    assert hidden not in [keys.get(hit.facts.asset.id) for hit in first.hits]
    assert hidden in [keys.get(hit.facts.asset.id) for hit in second.hits]
    said = " ".join(piece.text for hit in first.hits for piece in hit.pieces)
    assert not any(part in said for part in ITEMS[hidden].parts)


async def test_a_web_page_outside_a_service_identity_s_sources_is_never_returned(
    sources_world: World,
) -> None:
    world = sources_world
    keys = await world.keys()
    text = TEXTS[WEB_QUESTION]
    everything = frozenset(feed.source_id for feed in world.feeds.values())
    first, second = SERVICES
    found: dict[str, list[str | None]] = {}
    for label, name, asked in (
        ("first", first, None),
        ("first asking for all", first, everything),
        ("second", second, None),
    ):
        subject, scope = await world.service(name, asked)
        assert scope.narrowed is (asked is not None), label
        answer = await world.ask(text, subject, scope=scope)
        found[label] = [keys.get(hit.facts.asset.id) for hit in answer.hits]
    assert "frost" in found["first"]
    assert "override" not in found["first"]
    assert "override" not in found["first asking for all"]
    assert {"frost", "override"} <= set(found["second"])
