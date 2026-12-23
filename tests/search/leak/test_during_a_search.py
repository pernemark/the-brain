"""An item hidden while a search runs is not in its answer (M08-7 criterion 9, D13). SYNTHETIC
DATA ONLY.

Each change is made by another connection at one of three places: after OpenSearch's candidates are
verified, after Zoekt's are, and just before the revision facts are read. What is not claimed: a
change after the facts are read shows in the next call only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.permissions import revision_facts
from brain.search import combined_search
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, canary, everything, leaks
from tests.search.leak.oracle import ask
from tests.search.leak.world import EMBEDDER, describe, evidence, file, note, page
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

Act = Callable[[], Awaitable[None]]


def hook(patch: pytest.MonkeyPatch, place: str, act: Act) -> list[str]:
    """Run ``act`` once at ``place`` of the next search; the places reached."""
    reached: list[str] = []
    module: Any = revision_facts if place == "before the facts" else combined_search
    name = {
        "after the documents": "search_documents",
        "after the code": "code_candidates",
        "before the facts": "current",
    }[place]
    original = getattr(module, name)

    async def changed(*args: Any, **kwargs: Any) -> Any:
        if place == "before the facts":
            await act()
            reached.append(place)
        found = await original(*args, **kwargs)
        if place != "before the facts":
            await act()
            reached.append(place)
        return found

    patch.setattr(module, name, changed)
    return reached


PLACES = ("after the documents", "after the code", "before the facts")


async def test_an_item_hidden_meanwhile_is_not_shown(both: Both) -> None:
    kept, pages, repo = (
        await both.world.source(),
        await both.world.source(),
        await both.code.source(),
    )
    sources = (kept, pages, repo)
    for source in sources:
        await note(both, source)
    stays = [
        await page(both, kept, "second.txt", f"{WORD} {'word ' * 8}"),
        await page(both, kept, "third.txt", f"{WORD} {'word ' * 60}"),
    ]
    marks = [canary("meanwhile") for _ in range(4)]
    leaves = await page(both, pages, WORD, f"{WORD} {WORD} {marks[0]}", title=f"{WORD} {marks[1]}")
    asset, shard = await file(both, repo, 101, f"{WORD}/{WORD}", f"{WORD} {WORD} {marks[2]}")
    await describe(both, asset, f"{WORD} {marks[3]}", "https://example.test/file")
    await both.index(*sources, embedder=EMBEDDER)
    await both.serve(shard)
    world = both.world
    without = {
        leaves: await ask(both, "search", kept, repo),
        asset: await ask(both, "search", kept, pages),
    }
    assert [found.ids for found in without.values()] == [[asset, *stays], [leaves, *stays]]

    changes: dict[str, tuple[str, str]] = {
        "deleted": (
            "UPDATE assets SET deleted_at = now() WHERE id = %s",
            "UPDATE assets SET deleted_at = NULL WHERE id = %s",
        ),
        "disabled": (
            "UPDATE sources SET enabled = false FROM assets a "
            "WHERE a.source_id = sources.id AND a.id = %s",
            "UPDATE sources SET enabled = true FROM assets a "
            "WHERE a.source_id = sources.id AND a.id = %s",
        ),
    }
    for target, hidden in ((leaves, marks[:2]), (asset, marks[2:])):
        for change in ("revoked", *changes):
            for place in PLACES:
                case = f"{change}, {place}, {'code' if target == asset else 'page'}"
                whole = await ask(both, "search", *sources, limit=3)
                assert target in whole.ids[:2], case
                assert (len(whole.ids), whole.value.more) == (3, True), case

                async def act(target: Any = target, change: str = change) -> None:
                    if change == "revoked":
                        await evidence(both, [target], BOB)
                    else:
                        await world.execute(changes[change][0], target)

                with pytest.MonkeyPatch.context() as patch:
                    reached = hook(patch, place, act)
                    asked = await ask(both, "search", *sources, limit=3, usable=lambda _: True)
                assert reached == [place], case
                assert target in asked.offered(), case  # the search had it
                assert asked.ids == without[target].ids, case  # and is filled from the next
                assert asked.value.more is False, case
                assert leaks(everything(asked.value), hidden, [target]) == [], case
                assert target not in {facts.asset.id for facts in asked.judged}, case
                assert (asked.line_queries() == []) is (target == asset), case
                if change == "revoked":
                    await evidence(both, [target], ALICE)
                else:
                    await world.execute(changes[change][1], target)
