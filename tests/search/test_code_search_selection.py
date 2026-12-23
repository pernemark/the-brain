"""Zoekt is asked only about files verified for the caller (M08-5 criterion 14, second amendment of
2026-12-23). Synthetic data only.

Zoekt gives at most 500 candidates. When hidden files could be among them, a caller who filled the
budget read a hidden file from what fell out of it. The first tests repeat that attack on real
Zoekt, and show that a request for all repositories of the source would still answer it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.search import code_selection_calc as calc
from brain.search import zoekt_query_policy as query
from brain.search.code_results import CodeResults
from brain.search.search_errors import CodeIndexUnavailable
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_bulk import Shard, change, delete, shard
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

EMPTY = CodeResults((), False, None)
GUESSES = [f"api_key = 7f{digit}" for digit in "0123456789abcdef"]
ALL_GUESSES = "\n".join(GUESSES).encode() + b"\n"
ONLY_HIDDEN = "hidden_words"
TEXTS = [*GUESSES, ONLY_HIDDEN]
FILLER = ALL_GUESSES + ONLY_HIDDEN.encode() + b"\n"
SECRETS = {None: None, "c": b"api_key = 7fc31d\n", "4": b"api_key = 7f431d\n"}


async def all_candidates(code: CodeWorld, text: str, source: UUID) -> list[str]:
    """The candidates of the request before the amendment: every repository of the source."""
    asked = f"type:filename {query.literal(text)} case:auto {query.restriction([str(source)])}"
    body = {"Q": asked, "Opts": {"MaxDocDisplayCount": 500, "ShardMaxMatchCount": 10_000_000}}
    async with httpx.AsyncClient(base_url=code.zoekt_url, trust_env=False, timeout=60) as client:
        answer = (await client.post("/api/search", json=body)).json()
    return [file["FileName"] for file in answer["Result"]["Files"] or []]


async def served(code: CodeWorld, *shards: Shard) -> None:
    await code.until(shards[0].source, {f"r{made.repo}": made.snapshot for made in shards})


@dataclass
class Attack:
    """One state of the attack: its source and the path of the one visible file."""

    source: UUID
    visible: str


async def hidden_repositories(code: CodeWorld, secret: bytes | None) -> Attack:
    """499 fillers in a repository alice may not see. Her file is the last of her own, larger,
    repository, so it ranks after all of them."""
    source, visible = await code.source(), "z" * 40 + ".txt"
    fillers = {f"f{n:03d}.txt": FILLER for n in range(499)}
    own = {f"o{n:04d}.txt": b"other text\n" for n in range(1500)} | {visible: ALL_GUESSES}
    made = [await shard(code, source, 1, own, own), await shard(code, source, 2, fillers, ())]
    if secret is not None:
        made.append(await shard(code, source, 3, {"s": secret}, ()))
    await served(code, *made)
    return Attack(source, visible)


def own_files(
    lose: Callable[[CodeWorld, list[UUID]], Any], *, together: bool = False
) -> Callable[[CodeWorld, bytes | None], Any]:
    """Alice's own 520 files. She loses all but the one that is the last of the 500 candidates,
    and Zoekt still serves the shard with all. The secret is in another repository, or in this
    one."""

    async def attack(code: CodeWorld, secret: bytes | None) -> Attack:
        source = await code.source()
        own = {f"own{n:03d}.txt": FILLER for n in range(520)}
        inside = {"s": secret} if together and secret is not None else {}
        made = [await shard(code, source, 1, own | inside, own)]
        if secret is not None and not together:
            made.append(await shard(code, source, 2, {"s": secret}, ()))
        await served(code, *made)
        ranked = [name for name in await all_candidates(code, ONLY_HIDDEN, source) if name in own]
        visible = ranked[499]
        gone = [asset for path, asset in made[0].assets.items() if path != visible]
        await lose(code, gone)
        return Attack(source, visible)

    return attack


ATTACKS = {
    "hidden fillers": hidden_repositories,
    "deleted fillers": own_files(delete),
    "deleted fillers, secret in the same repository": own_files(delete, together=True),
    "changed fillers": own_files(lambda code, ids: change(code, ids, b"rewritten\n")),
}


def seen(found: CodeResults) -> tuple[Any, ...]:
    """An answer without the ids, which differ between the states."""
    return [(hit.asset.path, hit.lines) for hit in found.hits], found.more


@pytest.mark.parametrize("case", ATTACKS)
async def test_the_budget_tells_nothing_of_a_hidden_file(zoekt: CodeWorld, case: str) -> None:
    answers = []
    for guess, secret in SECRETS.items():
        attack = await ATTACKS[case](zoekt, secret)
        # As it was: the right guess, and only that, pushes the visible file out.
        lost = [
            text[-1]
            for text in GUESSES
            if attack.visible not in await all_candidates(zoekt, text, attack.source)
        ]
        assert lost == ([] if guess is None else [guess])
        found = [await zoekt.find(text, attack.source) for text in TEXTS]
        assert [len(answer.hits) for answer in found[:16]] == [1] * 16
        assert all(hit.hits[0].asset.path.endswith(attack.visible) for hit in found[:16])
        answers.append([seen(answer) for answer in found])
    assert answers[0] == answers[1] == answers[2]


async def test_a_repository_asked_by_exclusion_tells_nothing_either(zoekt: CodeWorld) -> None:
    answers = []
    own = {f"o{n:04d}.txt": b"other text\n" for n in range(2001)} | {"mine.txt": ALL_GUESSES}
    fillers = {f"f{n:03d}.txt": FILLER for n in range(199)}
    for secret in SECRETS.values():
        source = await zoekt.source()
        inside = {} if secret is None else {"s": secret}
        await served(zoekt, await shard(zoekt, source, 1, own | fillers | inside, own))
        tapped = q.Tapped()
        found = [await zoekt.find(text, source, transport=tapped) for text in TEXTS]
        assert " -(file:" in tapped.of("/api/search")[0].request["Q"]
        assert [len(answer.hits) for answer in found] == [1] * 16 + [0]
        answers.append([seen(answer) for answer in found])
    assert answers[0] == answers[1] == answers[2]


ODD = [
    "a\nb",
    'q"uote',
    "back\\slash",
    r"\Qx.y\E",
    "(a|b)*.txt",
    "[a-z]",
    "^$",
    "å/日本",
    "or",
    ".txt",
]


@pytest.mark.parametrize("how", ["included", "excluded"])
async def test_the_paths_of_a_selection_are_exact(
    zoekt: CodeWorld, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    if how == "excluded":
        monkeypatch.setattr(calc, "MAX_INCLUDED_PATHS", 0)
    source = await zoekt.source()
    shown = [*ODD, "Case.txt", "plain.txt"]
    twins = [
        "case.txt",
        "CASE.txt",
        "x\na\nb",
        "a",
        "axb",
        "xtxt",
        "plain.txt.bak",
        "a\nb\nc",
        "x.y",
    ]
    files = dict.fromkeys([*shown, *twins], b"a NEEDLE here\n")
    await served(zoekt, await shard(zoekt, source, 1, files, shown))
    # A lower-case text still matches any case: `case:yes` is that of the paths only.
    for text, expected in (("needle", shown), ("NEEDLE", shown), ("Needle", [])):
        for who, paths in ((None, expected), (q.bob(), twins if expected else [])):
            tapped = q.Tapped()
            found = await zoekt.find(text, source, who=who, transport=tapped)
            first = tapped.of("/api/search")[0]
            assert (" -(file:" in first.request["Q"]) == (how == "excluded")
            offered = [file["FileName"] for file in first.answer["Result"]["Files"] or []]
            assert sorted(offered) == sorted(paths)
            assert len(found.hits) == len(paths)


# --- by the requests, with a scripted Zoekt ------------------------------------------------------


async def made(code: CodeWorld, source: UUID, repo: int, **files: tuple[str, ...]) -> str:
    """A repository of these files, each granted to its principals; the name in Zoekt."""
    await code.mirror(source, repo, {name.encode(): b"needle\n" for name in files})
    for name, principals in files.items():
        await code.add(source, repo, name.encode(), b"needle\n", principals=principals)
    return c.repository_name(source, repo)


def asked(tapped: q.Tapped) -> list[str]:
    return [done.request["Q"].partition(" case:auto ")[2] for done in tapped.of("/api/search")]


async def test_only_repositories_with_a_shown_file_are_asked(code: CodeWorld) -> None:
    source = await code.source()
    mine, none, part = (
        await made(code, source, 1, a=(ALICE,), b=(ALICE,)),
        await made(code, source, 2, a=(BOB,)),
        await made(code, source, 3, a=(ALICE,), b=(BOB,)),
    )
    await code.run(source, c.scripted())
    listed = {
        name: await code.newest(source, n + 1) or "" for n, name in enumerate((mine, none, part))
    }
    tapped = c.scripted(listed=listed)
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert asked(tapped) == [rf'(r:^({mine})$ or (r:^({part})$ (file:"\\A(?:a)\\z" case:yes)))']
    tapped = c.scripted(listed={none: listed[none]})
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert [done.path for done in tapped.exchanges] == ["/api/list"]


async def test_a_snapshot_without_a_whole_manifest_is_not_asked_by_name(code: CodeWorld) -> None:
    source = await code.source()
    name = await made(code, source, 1, a=(ALICE,), b=(ALICE,))
    await code.run(source, c.scripted())
    snapshot = await code.newest(source, 1) or ""
    served_twice = c.listing({name: snapshot})
    served_twice["List"]["Repos"] += c.listing({name: "0" * 64})["List"]["Repos"]
    for answered in (c.listing({name: "0" * 64}), served_twice, c.listing({name: "HEAD"})):
        tapped = q.Tapped(lambda _, body=answered: httpx.Response(200, json=body))  # type: ignore[misc]
        assert await code.find("needle", source, transport=tapped) == EMPTY
        assert [done.path for done in tapped.exchanges] == ["/api/list"]
    # The revision archived for `b` goes, and its manifest row with it; the shard still holds it.
    await code.add(source, 1, b"b", b"newer needle\n", kind="changed")
    await code.execute(
        "DELETE FROM asset_revisions r USING assets a WHERE a.id = r.asset_id "
        "AND r.id <> a.current_revision_id AND a.source_id = %s",
        source,
    )
    assert await code.rows("SELECT path FROM code_index_files") == [("a",)]
    tapped = c.scripted(listed={name: snapshot})
    await code.find("needle", source, transport=tapped)
    assert asked(tapped) == [rf'((r:^({name})$ (file:"\\A(?:a)\\z" case:yes)))']


async def test_a_shard_that_changes_during_the_search(code: CodeWorld) -> None:
    source = await code.source()
    name = await made(code, source, 1, a=(ALICE,))
    await code.run(source, c.scripted())
    old = await code.newest(source, 1) or ""
    await code.mirror(source, 1, {b"b": b"needle\n"})
    await code.add(source, 1, b"b", b"needle\n")
    await code.run(source, c.scripted())
    new = await code.newest(source, 1) or ""
    assert old != new

    def zoekt(*versions: str) -> q.Tapped:
        """Serves these versions, one for each list call, and gives of each version one file."""
        rest, current = list(versions), [""]

        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/list":
                current[0] = rest.pop(0)
                return httpx.Response(200, json=c.listing({name: current[0]}))
            path = "a" if current[0] == old else "b"
            return httpx.Response(200, content=json.dumps(c.answer(c.file_match(name, new, path))))

        return q.Tapped(handle)

    # While the old shard is served, its manifest counts, and nothing of the newer one.
    before = zoekt(old, old)
    assert await code.find("needle", source, transport=before) == EMPTY  # it gives `a` of the new
    assert asked(before) == [f"(r:^({name})$)"]
    once = zoekt(old, new, new, new)
    found = await code.find("needle", source, transport=once)
    assert [hit.asset.path for hit in found.hits] == ["acme/widgets/b"]  # not `a` of the first
    assert len(once.of("/api/list")) == 4
    assert len(once.of("/api/search")) == 3  # names, names again, the lines of one file
    twice = zoekt(old, new, old, new)
    with pytest.raises(CodeIndexUnavailable) as caught:
        await code.find("needle", source, transport=twice)
    assert str(caught.value) == CodeIndexUnavailable.text
    assert len(twice.of("/api/search")) == 2
    gone = zoekt(new, old, new, new)
    assert (await code.find("needle", source, transport=gone)).hits
