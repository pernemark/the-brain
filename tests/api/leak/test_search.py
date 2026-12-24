"""``GET /search`` beside many hidden matches (M10-6 criteria 4, 9 and decision 5). Real
PostgreSQL, OpenSearch, Zoekt and S3. SYNTHETIC DATA ONLY.

What is not claimed (M08-7 criterion 11): the order of visible items that match about as well can
follow the statistics of hidden ones, and with more than 200 hidden candidates that still carry
the caller's old terms a visible item can be missing until the next index job. The visible items
here differ clearly, and there are 62 hidden ones.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.api.leak.marks import Mark
from tests.api.leak.oracle import Watch, alike, every_log
from tests.api.leak.surface import Run, read, related, search
from tests.api.leak.world import ApiLeakWorld, App
from tests.search import query_support as q
from tests.search.leak import world as lower
from tests.search.leak.canaries import WORD, canary
from tests.search.support import BOB

pytestmark = pytest.mark.anyio

HIDDEN_WORD, NO_WORD = "wildebeest", "quagga"


async def test_sixty_better_hidden_matches_change_nothing(leak: ApiLeakWorld, app: App) -> None:
    """The title, the snippet, the order and ``more`` of the visible matches. Two of the hidden
    files hold the bytes of a visible one, so they share its blobs: their titles and paths are
    nowhere, and the visible item is found once."""
    there = len(leak.visible)
    asked = [search(WORD, limit=str(limit)) for limit in (1, there - 1, there, 50)]
    asked += [search(text, limit="50") for text in (HIDDEN_WORD, NO_WORD)]
    asked += [read(asset) for asset in leak.visible]
    runs = [leak.alice(), Run("alice"), leak.service()]
    with every_log() as log:
        watch = Watch(app.surface, log)
        before = [await watch.all(run, asked) for run in runs]
        found = [json.loads(seen.answer.body) for seen in before[0][:4]]
        ids = list(map(str, leak.visible))
        for limit, body in zip((1, there - 1, there, 50), found, strict=True):
            assert [result["asset"] for result in body["results"]] == ids[:limit]
            assert body["more"] is (limit < there)
        titles = [title for title, _, _ in lower.VISIBLE]
        assert [result["title"] for result in found[3]["results"]] == titles
        assert all(WORD in result["content"] for result in found[3]["results"])

        mark, twin = canary("counted"), canary("twin")
        files = {
            f"{mark}/{HIDDEN_WORD}/{n}/{WORD}": f"{WORD} {WORD} {WORD} {n}\n".encode()
            for n in range(60)
        }
        for n, (_, _, body) in enumerate(lower.VISIBLE[:2]):
            files[f"{twin}/{n}"] = body.encode() + b"\n"
        theirs = await leak.both.files(leak.main, 201, files, documents=True)
        hidden = list(theirs.assets.values())
        for asset in hidden:
            await lower.describe(leak.both, asset, f"{WORD} {mark}", f"https://example.test/{mark}")
        leak.files.shards.append(theirs)
        await leak.files.index()
        control = await watch.ask(leak.alice(), search(WORD, limit="50"))
        shown = json.loads(control.answer.body)
        assert len(shown["results"]) == 50
        assert shown["more"]
        assert len({r["asset"] for r in shown["results"]} & set(map(str, hidden))) >= 47
        twins = [theirs.assets[f"{twin}/{n}"] for n in range(2)]
        same = [json.loads((await watch.ask(leak.alice(), read(a))).answer.body) for a in twins]
        assert [body["results"][0]["content"] for body in same] == [
            result["content"]
            for result in (
                json.loads(seen.answer.body)["results"][0] for seen in before[0][-there:][:2]
            )
        ]

        await lower.evidence(leak.both, hidden, BOB)
        marks: dict[Mark, str] = {mark: "the sixty", twin: "a file with the bytes of another"}
        watch.marks = marks | dict.fromkeys(hidden, "a hidden file")
        for run, first in zip(runs, before, strict=True):
            again = await watch.all(run, asked)
            alike(first, again, asked)
            # What only hidden items hold is found as what no item holds.
            assert _results(again[4]) == _results(again[5])
        offered = {asset for asset, _ in app.opensearch.candidates()}
        assert set(map(str, hidden)) <= offered  # the engine still holds them


def _results(seen: Any) -> list[str]:
    return [result["asset"] for result in json.loads(seen.answer.body)["results"]]


async def test_what_only_the_index_still_says_is_not_shown(leak: ApiLeakWorld, app: App) -> None:
    """Between a rename and the next index job the index holds the old title and path of a visible
    item. The answer has those of the catalog."""
    world, question = leak.both.world, search(WORD, limit="50")
    with every_log() as log:
        watch = Watch(app.surface, log)
        before = json.loads((await watch.ask(leak.alice(), question)).answer.body)
        old = canary("retitled"), canary("moved")
        documents = await world.documents()
        lying = {
            f"{asset}:0": documents[f"{asset}:0"]
            | {"title": f"{WORD} {old[0]}", "path": f"{old[1]}/{WORD}"}
            for asset in leak.visible
        }
        await q.put(world, await world.index(), lying)
        held = await world.documents()
        assert all(held[key]["title"] == lying[key]["title"] for key in lying)
        watch.marks = {old[0]: "the old title", old[1]: "the old path"}
        after = json.loads((await watch.ask(leak.alice(), question)).answer.body)
    # The order may follow what the index holds; every result is the one of before.
    shown = [{result["asset"]: result for result in body["results"]} for body in (before, after)]
    assert shown[0] == shown[1]
    assert len(shown[0]) == len(leak.visible)


async def test_only_a_searched_source_is_told_to_be_partial(leak: ApiLeakWorld, app: App) -> None:
    """A partial source outside the searched scope changes nothing, though the caller is entitled
    to it. That one of the searched sources is partial is told on purpose (M10-10), by the
    warning alone: not which, and not how many."""

    async def partial(*sources: Any) -> None:
        for source in (leak.main, leak.disabled, leak.outside):
            await lower.note(leak.both, source, partial=source in sources)

    question = search(WORD, limit="50")
    everything = Run("alice")
    around = related(leak.visible[0], depth="3")
    visible = [question, around, *[read(asset) for asset in leak.visible]]
    with every_log() as log:
        watch = Watch(app.surface, log)
        narrow = await watch.all(leak.alice(), visible)
        whole = await watch.all(everything, visible)
        assert [seen.answer for seen in narrow] == [seen.answer for seen in whole]
        await partial(leak.disabled, leak.outside)
        alike(narrow, await watch.all(leak.alice(), visible), visible)
        told = []
        for sources in ((leak.disabled,), (leak.outside,), (leak.disabled, leak.outside)):
            await partial(*sources)
            answers = await watch.all(everything, visible)
            told.append(answers[0])
            alike(whole[1:], answers[1:], visible[1:])  # these are of one source, a complete one
        assert told[1] == told[2] == told[0]
        first, last = json.loads(whole[0].answer.body), json.loads(told[0].answer.body)
        assert (first["warnings"], last["warnings"]) == ([], ["scope_incomplete"])
        assert first | {"warnings": last["warnings"]} == last
