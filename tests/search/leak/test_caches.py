"""A shared decision cache changes no answer (M08-7 criterion 7). SYNTHETIC DATA ONLY.

Nothing in ``brain.search`` keeps an answer, a candidate or a text between calls
(``test_surfaces.py``), so the decisions are the only thing a call can take over from another.
One cache serves every call of a case, and each answer is the one a new cache gives.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from tests.search import query_support as q
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, everything
from tests.search.leak.oracle import Asked, Function, ask
from tests.search.leak.world import (
    collect,
    current_revision,
    evidence,
    file,
    note,
    page,
)
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

FUNCTIONS: tuple[Function, ...] = ("search", "documents")
HOUR = Freshness(3_600)
Call = tuple[tuple[UUID, ...], dict[str, Any]]


async def alike(both: Both, function: Function, calls: list[Call]) -> list[Asked]:
    """The answers of ``calls`` in this order over one cache, each as with a new one."""
    cache, found = DecisionCache(300), []
    for sources, values in calls:
        alone = await ask(both, function, *sources, **values)
        shared = await ask(both, function, *sources, cache=cache, **values)
        assert everything(shared.value) == everything(alone.value)
        assert shared.value == alone.value
        found.append(shared)
    assert len(cache) > 0
    # Every call again, now that the cache holds the decisions of all of them.
    for (sources, values), first in zip(calls, found, strict=True):
        again = await ask(both, function, *sources, cache=cache, **values)
        assert again.value == first.value
    return found


@pytest.mark.parametrize("function", FUNCTIONS)
async def test_two_subjects_two_scopes_and_two_windows(both: Both, function: Function) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    for source in (pages, repo):
        await note(both, source)
    hers, his = ("hers-page", "hers.txt"), ("his-page", "his.txt")
    made: dict[str, UUID] = {}
    shards = []
    for number, (names, principal) in enumerate(((hers, ALICE), (his, BOB)), start=101):
        made[names[0]] = await page(both, pages, names[0], f"{WORD} {number}", principal)
        made[names[1]], shard = await file(both, repo, number, names[1], WORD, principal)
        shards.append(shard)
    made["shared"], shard = await file(both, repo, 103, "shared.txt", WORD, ALICE, BOB)
    await both.index(pages, repo)
    await both.serve(*shards, shard)
    everywhere = (pages, repo)

    def seen(names: tuple[str, ...]) -> set[UUID]:
        return {made[name] for name in names}

    alice: Call = (everywhere, {"who": q.alice()})
    bob: Call = (everywhere, {"who": q.bob()})
    for calls, expected in (([alice, bob], [hers, his]), ([bob, alice], [his, hers])):
        found = await alike(both, function, calls)
        assert [set(asked.ids) for asked in found] == [
            seen((*names, "shared")) for names in expected
        ]

    wide, narrow = alice, ((pages,), {"who": q.alice()})
    for calls in ([wide, narrow], [narrow, wide]):
        found = await alike(both, function, calls)
        sizes = {len(asked.ids) for asked in found}
        assert sizes == {3, 1}
        assert [set(a.ids) for a in found if len(a.ids) == 1] == [seen(("hers-page",))]

    await evidence(both, [*seen(hers)], ALICE, age=timedelta(hours=2))
    long: Call = (everywhere, {"who": q.alice(), "freshness": q.DAY})
    short: Call = (everywhere, {"who": q.alice(), "freshness": HOUR})
    for calls in ([long, short], [short, long]):
        found = await alike(both, function, calls)
        for (_, values), asked in zip(calls, found, strict=True):
            old = hers if values["freshness"] == q.DAY else ()
            assert set(asked.ids) == seen((*old, "shared"))


async def test_a_change_between_two_calls_takes_effect_at_once(both: Both) -> None:
    """Each change alone: the item is gone from the next answer, and back once it is undone."""
    kept, pages, repo = [
        await both.world.source(),
        await both.world.source(),
        await both.code.source(),
    ]
    sources = (kept, pages, repo)
    for source in sources:
        await note(both, source)
    stays = await page(both, kept, "stays", f"{WORD} {WORD}", title=WORD)
    await both.index(kept, pages, repo)
    before = {function: await ask(both, function, *sources) for function in FUNCTIONS}
    assert before["search"].ids == [stays]

    leaving = [await page(both, pages, "leaves", WORD)]
    asset, shard = await file(both, repo, 101, "leaves.txt", WORD)
    leaving.append(asset)
    groups = [await collect(both, pages, leaving[:1]), await collect(both, repo, leaving[1:])]
    await both.index(kept, pages, repo)
    await both.serve(shard)
    revisions = [await q.revision_of(both.world, one) for one in leaving]
    world = both.world

    async def revoke() -> None:
        await evidence(both, leaving, BOB)

    async def grant() -> None:
        await evidence(both, leaving, ALICE)

    async def fail() -> None:
        for one in leaving:
            await current_revision(both, one, "failed")

    async def succeed() -> None:
        for one, revision in zip(leaving, revisions, strict=True):
            await world.execute(
                "UPDATE assets SET current_revision_id = %s WHERE id = %s", revision, one
            )

    def run(sql: str, *params: object) -> Callable[[], Awaitable[None]]:
        return lambda: world.execute(sql, *params)

    changes: dict[str, tuple[Callable[[], Awaitable[None]], Callable[[], Awaitable[None]]]] = {
        "revoked": (revoke, grant),
        "deleted": (
            run("UPDATE assets SET deleted_at = now() WHERE id = ANY(%s)", leaving),
            run("UPDATE assets SET deleted_at = NULL WHERE id = ANY(%s)", leaving),
        ),
        "retired": (
            run("UPDATE collections SET retired_at = now() WHERE id = ANY(%s)", groups),
            run("UPDATE collections SET retired_at = NULL WHERE id = ANY(%s)", groups),
        ),
        "disabled": (
            run("UPDATE sources SET enabled = false WHERE id = ANY(%s)", [pages, repo]),
            run("UPDATE sources SET enabled = true WHERE id = ANY(%s)", [pages, repo]),
        ),
        "failed": (fail, succeed),
    }
    for function in FUNCTIONS:
        cache = DecisionCache(300)
        for name, (change, undo) in changes.items():
            case = f"{function}, {name}"
            first = await ask(both, function, *sources, cache=cache)
            assert set(first.ids) == {stays, *leaving}, case
            await change()
            second = await ask(both, function, *sources, cache=cache)
            assert everything(second.value) == everything(before[function].value), case
            assert second.value == before[function].value, case
            await undo()
            third = await ask(both, function, *sources, cache=cache)
            assert third.ids == first.ids, case
