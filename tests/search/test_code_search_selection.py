"""Zoekt is asked only about repositories the caller may read in full (M08-5 criteria 14 and 15,
second and third amendments of 2026-12-23). Synthetic data only.

Zoekt gives at most 500 candidates. When hidden files could be among them, a caller who filled the
budget read a hidden file from what fell out of it. The first tests repeat that attack on real
Zoekt, and show that a request for all repositories of the source would still answer it. What Zoekt
reads costs time as well, and it ends a search after 10 s: `test_code_search_wall_time.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.search import zoekt_query_policy as query
from brain.search.code_results import CodeResults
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
    lose: Callable[[CodeWorld, list[UUID]], Any],
) -> Callable[[CodeWorld, bytes | None], Any]:
    """Alice's own 520 files. She loses all but the one that is the last of the 500 candidates,
    and Zoekt still serves the shard with all. The secret is in another repository."""

    async def attack(code: CodeWorld, secret: bytes | None) -> Attack:
        source = await code.source()
        own = {f"own{n:03d}.txt": FILLER for n in range(520)}
        made = [await shard(code, source, 1, own, own)]
        if secret is not None:
            made.append(await shard(code, source, 2, {"s": secret}, ()))
        await served(code, *made)
        ranked = [name for name in await all_candidates(code, ONLY_HIDDEN, source) if name in own]
        visible = ranked[499]
        gone = [asset for path, asset in made[0].assets.items() if path != visible]
        await lose(code, gone)
        return Attack(source, visible)

    return attack


# Each with the number of hits for a guess. A deleted file takes its repository out of the search;
# a changed one, whose new text alice may see, does not.
ATTACKS = {
    "hidden fillers": (hidden_repositories, 1),
    "deleted fillers": (own_files(delete), 0),
    "changed fillers": (own_files(lambda code, ids: change(code, ids, b"rewritten\n")), 1),
}


def seen(found: CodeResults) -> tuple[Any, ...]:
    """An answer without the ids, which differ between the states."""
    return [(hit.asset.path, hit.lines) for hit in found.hits], found.more


@pytest.mark.parametrize("case", ATTACKS)
async def test_the_budget_tells_nothing_of_a_hidden_file(zoekt: CodeWorld, case: str) -> None:
    answers = []
    build, count = ATTACKS[case]
    for guess, secret in SECRETS.items():
        attack = await build(zoekt, secret)
        # As it was: the right guess, and only that, pushes the visible file out.
        lost = [
            text[-1]
            for text in GUESSES
            if attack.visible not in await all_candidates(zoekt, text, attack.source)
        ]
        assert lost == ([] if guess is None else [guess])
        found = [await zoekt.find(text, attack.source) for text in TEXTS]
        assert [len(answer.hits) for answer in found[:16]] == [count] * 16
        shown = {hit.asset.path for answer in found for hit in answer.hits}
        assert all(path.endswith(attack.visible) for path in shown)
        answers.append([seen(answer) for answer in found])
    assert answers[0] == answers[1] == answers[2]


async def test_a_file_behind_600_invisible_ones_is_found(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    hidden = {f"f{n:03d}.txt": b"needle\n" for n in range(600)}
    mine = {f"o{n:04d}.txt": b"other text\n" for n in range(1500)} | {"z" * 40: b"needle\n"}
    made = [await shard(zoekt, source, 1, mine, mine), await shard(zoekt, source, 2, hidden, ())]
    await served(zoekt, *made)
    assert "z" * 40 not in await all_candidates(zoekt, "needle", source)
    found = await zoekt.find("needle", source)
    assert [hit.asset.id for hit in found.hits] == [made[0].assets["z" * 40]]
    assert not found.more


async def test_a_change_and_a_deletion_before_the_next_index_run(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    files = {name: b"needle %s\n" % name for name in (b"a.txt", b"b.txt", b"c.txt")}
    made = await zoekt.repository(source, 1, files)
    await zoekt.index(source)

    async def names() -> list[str]:
        found = await zoekt.find("needle", source)
        return sorted(line.text for hit in found.hits for line in hit.lines)

    assert await names() == ["needle a.txt", "needle b.txt", "needle c.txt"]
    await zoekt.mirror(source, 1, {b"a.txt": b"needle new\n"})
    await zoekt.add(source, 1, b"a.txt", b"needle new\n", kind="changed")
    assert await names() == ["needle b.txt", "needle c.txt"]
    await zoekt.delete(source, 1, b"b.txt")
    tapped = q.Tapped()
    assert await zoekt.find("needle", source, transport=tapped) == EMPTY
    assert tapped.of("/api/search") == []
    await zoekt.index(source)
    assert await names() == ["needle c.txt", "needle new"]
    assert len(made) == 3


# --- by the requests, with a scripted Zoekt ------------------------------------------------------


async def made(code: CodeWorld, source: UUID, repo: int, **files: tuple[str, ...]) -> str:
    """A repository of these files, each granted to its principals; the name in Zoekt."""
    await code.mirror(source, repo, {name.encode(): b"needle\n" for name in files})
    for name, principals in files.items():
        await code.add(source, repo, name.encode(), b"needle\n", principals=principals)
    return c.repository_name(source, repo)


def asked(tapped: q.Tapped) -> list[str]:
    """Of each request of step 1: its repositories and its snapshots."""
    found: list[str] = []
    for done in tapped.of("/api/search"):
        names, _, rest = done.request["Q"].partition(" (type:filename ")
        found.append(f"{names} {rest.partition(' case:auto ')[2].removesuffix(')')}")
    return found


async def test_only_repositories_that_are_all_readable_are_asked(code: CodeWorld) -> None:
    source = await code.source()
    mine, none, part = (
        await made(code, source, 1, a=(ALICE,), b=(ALICE,)),
        await made(code, source, 2, a=(BOB,)),
        await made(code, source, 3, a=(ALICE,), b=(BOB,)),
    )
    await code.run(source, c.scripted())
    names = enumerate((mine, none, part), 1)
    listed = {name: await code.newest(source, repo) or "" for repo, name in names}
    tapped = c.scripted(listed=listed)
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert [done.request["Q"] for done in tapped.of("/api/list")] == [f"r:^({mine})$"]
    assert asked(tapped) == [f"r:^({mine})$ (branch:{listed[mine]})"]
    tapped = c.scripted(listed={none: listed[none], part: listed[part]})
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert [done.request["Q"] for done in tapped.exchanges] == [f"r:^({mine})$"]


async def test_a_snapshot_without_a_whole_manifest_is_not_asked(code: CodeWorld) -> None:
    source = await code.source()
    name = await made(code, source, 1, a=(ALICE,), b=(ALICE,))
    await code.run(source, c.scripted())
    snapshot = await code.newest(source, 1) or ""
    served_twice = c.listing({name: snapshot})
    served_twice["List"]["Repos"] += c.listing({name: "0" * 64})["List"]["Repos"]
    before = c.listing({name: snapshot})  # a shard from before the branch named the snapshot
    before["List"]["Repos"][0]["Repository"]["Branches"][0]["Name"] = "brain"
    unknown = c.listing({name: "0" * 64})
    for answered in (unknown, served_twice, c.listing({name: "HEAD"}), before):
        tapped = q.Tapped(lambda _, body=answered: httpx.Response(200, json=body))  # type: ignore[misc]
        assert await code.find("needle", source, transport=tapped) == EMPTY
        assert [done.path for done in tapped.exchanges] == ["/api/list"]
    # The revision archived for `b` goes, and its manifest row with it; the shard still holds it.
    # Its evidence goes too, which the newer revision was stored under.
    await code.add(source, 1, b"b", b"newer needle\n", kind="changed")
    await code.execute("UPDATE asset_revisions SET evidence_id = NULL")
    await code.execute(
        "WITH gone AS (DELETE FROM asset_revisions r USING assets a WHERE a.id = r.asset_id "
        "AND r.id <> a.current_revision_id AND a.source_id = %s RETURNING r.id) "
        "DELETE FROM permission_evidence WHERE revision_id IN (SELECT id FROM gone)",
        source,
    )
    assert await code.rows("SELECT path FROM code_index_files") == [("a",)]
    tapped = c.scripted(listed={name: snapshot})
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert tapped.exchanges == []


async def test_the_manifest_is_that_of_the_served_snapshot(code: CodeWorld) -> None:
    source = await code.source()
    name = await made(code, source, 1, a=(ALICE,))
    await code.run(source, c.scripted())
    old = await code.newest(source, 1) or ""
    await code.mirror(source, 1, {b"b": b"needle\n"})
    await code.add(source, 1, b"b", b"needle\n")
    await code.run(source, c.scripted())
    new = await code.newest(source, 1) or ""
    assert old != new
    # Zoekt loads the new shard during the search: its files are not those of the old manifest.
    offered = c.answer(c.file_match(name, new, "a"), c.file_match(name, old, "b"))
    tapped = c.scripted(offered, {name: old})
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert asked(tapped) == [f"r:^({name})$ (branch:{old})"]
    assert len(tapped.of("/api/list")) == 1
    offered = c.answer(c.file_match(name, old, "a"))
    found = await code.find("needle", source, transport=c.scripted(offered, {name: old}))
    assert [hit.asset.path for hit in found.hits] == ["acme/widgets/a"]
