"""What the scope and the subject leave out (M08-7 criterion 8). SYNTHETIC DATA ONLY."""

from __future__ import annotations

import pytest

from brain.permissions import evaluator
from brain.permissions.scope_policy import EffectiveScope
from brain.search.code_results import CodeResults
from brain.search.combined_results import SearchResults
from brain.search.document_results import DocumentResults
from tests.search import query_support as q
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, canary, everything, leaks
from tests.search.leak.oracle import NOTHING, Function, ask
from tests.search.leak.world import S, evidence, file, nobody, note, page
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

FUNCTIONS: tuple[Function, ...] = ("search", "documents", "code")
EMPTY = {
    "search": NOTHING,
    "documents": DocumentResults((), False, None),
    "code": CodeResults((), False, None),
}


async def test_a_pair_that_is_not_the_subjects_asks_nothing(both: Both) -> None:
    source = await both.code.source()  # without a pass note: any other answer would be partial
    asset, shard = await file(both, source, 101, WORD, WORD, "public")
    await both.index(source)
    await both.serve(shard)
    refused = {
        "other principals": q.scope(q.bob(), source),
        "more principals": EffectiveScope(
            frozenset({source}), S.principals | q.bob().principals, narrowed=False
        ),
        "no principals": EffectiveScope(frozenset({source}), frozenset(), narrowed=False),
        "empty": q.scope(S),
    }
    for function in FUNCTIONS:
        assert (await ask(both, function, source)).ids == [asset]
        for name, scope in refused.items():
            asked = await ask(both, function, scope=scope)
            assert asked.value == EMPTY[function], f"{function}, {name}"
            assert asked.requests == 0, f"{function}, {name}"


async def test_a_subject_without_principals_sees_what_the_rule_lets_it_see(both: Both) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    who = nobody()
    (own,) = who.principals
    readers = {
        "open": ("public",),
        "open-too": (ALICE, "public"),
        "own": (own.value,),
        "other": (f"{own.value}-else",),
        "alice": (ALICE,),
        "bob": (BOB,),
    }
    made, shards = {}, []
    for number, (name, principals) in enumerate(readers.items(), start=101):
        # Granted to alice first: the engine refuses to record a platform principal.
        made[name] = await page(both, pages, name, f"{WORD} {name}")
        made[f"{name}.txt"], shard = await file(both, repo, number, f"{name}.txt", WORD)
        shards.append(shard)
        await evidence(both, [made[name], made[f"{name}.txt"]], *principals)
    await both.index(pages, repo)
    await both.serve(*shards)
    scope = q.scope(who, pages, repo)
    async with both.world.connect() as conn:
        allowed = {
            asset
            for asset in made.values()
            if (await evaluator.decide(conn, who, scope, asset, freshness=q.DAY)).visible
        }
    assert allowed == {
        made[f"{name}{end}"] for name in ("open", "open-too", "own") for end in ("", ".txt")
    }
    for function in FUNCTIONS:
        expected = {asset for name, asset in made.items() if name.endswith(".txt")}
        expected = allowed & expected if function == "code" else allowed
        assert set((await ask(both, function, pages, repo, who=who)).ids) == expected


async def test_a_source_left_out_is_as_if_it_were_not_there(both: Both) -> None:
    """The source left out has the note of a partial pass, so ``partial`` would show it."""
    pages, repo = await both.world.source(), await both.code.source()
    left = [await both.world.source(), await both.code.source()]
    for source in (pages, repo):
        await note(both, source)
    for source in left:
        await note(both, source, partial=True)
    await page(both, pages, WORD, f"{WORD} {WORD}", title=WORD)
    _, mine = await file(both, repo, 101, "third.txt", f"{WORD} and other words")
    await both.index(pages, repo)
    await both.serve(mine)
    before = {function: await ask(both, function, pages, repo) for function in FUNCTIONS}
    marks = [canary("left"), canary("left")]
    other = await page(both, left[0], f"{marks[0]}/{WORD}", f"{WORD} {marks[1]}", title=WORD)
    another, theirs = await file(both, left[1], 101, f"{marks[0]}/{WORD}", f"{WORD} {marks[1]}")
    await both.index(pages, repo, *left)
    await both.serve(mine, theirs)
    wide = await ask(both, "search", pages, repo, *left)
    assert {other, another} <= set(wide.ids)
    assert wide.value != before["search"].value
    for function, first in before.items():
        asked = await ask(both, function, pages, repo)
        assert asked.value == first.value, function
        assert everything(asked.value) == everything(first.value), function
        assert asked.requests > 0
        assert leaks(asked.sent(), marks, left) == [], function
        received = [*asked.opensearch.exchanges, *asked.zoekt.exchanges]
        text = "\n".join(done.received.decode() for done in received)
        assert leaks(text, marks, [*left, other, another]) == [], function
        if function == "search":
            assert isinstance(asked.value, SearchResults)
            assert not asked.value.partial
