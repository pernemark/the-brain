"""The index follows the sources (``docs/work/M08-8.md`` criterion 7), and an item that the first
asker may not see changes nothing of her answer (criterion 6, the comparison). Its own world,
because it edits the sources: one item of each type is changed there, one is deleted, and the
sources are synced again. Synthetic data only.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.search.sources.corpus import ITEMS
from tests.search.sources.feeds import ShareFeed
from tests.search.sources.questions import QUESTIONS
from tests.search.sources.world import World, build

pytestmark = pytest.mark.anyio

# source, item, its new text, a question for it, a part of the new text and one of the old text
CHANGES = (
    (
        "site",
        "firmware",
        "A new firmware image now arrives over the radio link during the night window.",
        "night window: firmware over the radio link",
        "over the radio link",
        "Keep the mains supply",
    ),
    (
        "wiki",
        "calibration",
        "Every autumn the CO2 probe is calibrated inside the blue reference bag.",
        "blue reference bag, autumn CO2 calibration",
        "blue reference bag",
        "press the zero button",
    ),
    (
        "tracker",
        "drift",
        "Condensation under the glass lid makes the humidity value jump.",
        "glass lid condensation, humidity jumping",
        "Condensation",
        "After heavy",
    ),
    (
        "forge",
        "pump",
        "SETTLE_SECONDS = 900\n",
        "SETTLE_SEC",
        "SETTLE_SECONDS = 900",
        "PAUSE_SECONDS = 600",
    ),
    (
        "share",
        "filter",
        "Fit a fresh intake dust cartridge at the start of each month.",
        "fresh cartridge each month for the intake",
        "fresh intake dust cartridge",
        "Wash the intake dust",
    ),
)
# source, item, a question that finds it
DELETIONS = (
    ("site", "water", "water"),
    ("wiki", "escalation", "escalation"),
    ("tracker", "relay", "chatter"),
    ("forge", "vents", "code-vents"),
    ("share", "spares", "spares"),
)
# The item whose source does not serve it at first, and the question it answers as well.
LATE, ASKED = "keyaccounts", "warranty"
TEXTS = {question.key: question.text for question in QUESTIONS}


async def _found(world: World, text: str) -> dict[str, Any]:
    keys = await world.keys()
    found = await world.ask(text)
    return {keys.get(hit.facts.asset.id, hit.facts.asset.path): hit for hit in found.hits}


def _shown(hits: dict[str, Any]) -> str:
    return " ".join(piece.text for hit in hits.values() for piece in hit.pieces)


async def _answer(world: World, text: str) -> list[tuple[str, str, list[tuple[Any, str]]]]:
    """What of an answer does not depend on the run: which items, in which order, what is shown."""
    hits = await _found(world, text)
    return [
        (key, hit.facts.source_revision, [(piece.anchor, piece.text) for piece in hit.pieces])
        for key, hit in hits.items()
    ]


async def test_a_hidden_item_changes_nothing_and_changes_follow() -> None:
    async with build(absent=frozenset({LATE})) as world:
        # Never served: the answer of the first asker. Then the source serves it.
        before = await _answer(world, TEXTS[ASKED])
        assert LATE not in await world.keys()
        share = world.feeds["share"]
        assert isinstance(share, ShareFeed)
        share.write(LATE, ITEMS[LATE].parts[0])
        await world.run("share")
        keys = await world.keys()
        assert LATE in keys.values()
        second = await world.ask(TEXTS[ASKED], world.user(second=True))
        assert LATE in [keys.get(hit.facts.asset.id) for hit in second.hits]
        assert await _answer(world, TEXTS[ASKED]) == before

        revisions = {}
        for source, key, text, _, _, old in CHANGES:
            (asset,) = [a for a, k in (await world.keys()).items() if k == key]
            _, revisions[key] = await world.content(asset)
            assert old in _shown({key: (await _found(world, old))[key]})
            await world.feeds[source].change(key, text)
        for source, key, asked in DELETIONS:
            assert key in await _found(world, TEXTS[asked]), key
            await world.feeds[source].delete(key)
        for source, *_ in CHANGES:
            await world.run(source, "sync", "reconcile")

        for _, key, _, question, new, old in CHANGES:
            hits = await _found(world, question)
            assert key in hits, (key, list(hits))
            assert any(new in piece.text for piece in hits[key].pieces), (
                key,
                [p.text for p in hits[key].pieces],
            )
            (asset,) = [a for a, k in (await world.keys()).items() if k == key]
            _, revision = await world.content(asset)
            assert revision != revisions[key]
            assert hits[key].facts.source_revision == revision
            assert old not in _shown(await _found(world, old)), key
        for _, key, question in DELETIONS:
            assert key not in await _found(world, TEXTS[question]), key
