"""What a caller may learn from content they may not see (M08-5 criteria 6 and 9, amendment of
2026-12-23): nothing, not even from the size of what Zoekt finds. Real Zoekt and indexer.

Zoekt is first asked which files match, without their text, and for lines only of verified files.
Each case here gave a caller an error that depended on hidden content when both were one request.
Synthetic data only.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.search import zoekt_query_policy as query
from brain.search.code_results import CodeResults
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable
from brain.search.zoekt_client import MAX_RESPONSE_BYTES
from tests.permissions.leak.harness import serialise
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_bulk import shard
from tests.search.code_support import CodeWorld
from tests.search.support import BOB

pytestmark = pytest.mark.anyio

EMPTY = CodeResults((), False, None)
HEX = "0123456789abcdef"


async def with_text(code: CodeWorld, text: str, source: UUID) -> int:
    """The size of Zoekt's answer to a request that asks for the text of every candidate."""
    options = {"MaxDocDisplayCount": 500, "ChunkMatches": True}
    asked = f"{query.literal(text)} case:auto {query.restriction([str(source)])}"
    async with httpx.AsyncClient(base_url=code.zoekt_url, trust_env=False, timeout=60) as client:
        response = await client.post("/api/search", json={"Q": asked, "Opts": options})
    return len(response.content)


def asked_for_lines(tapped: q.Tapped) -> list[str]:
    """The files whose lines were asked for."""
    return [
        match["FileName"]
        for done in tapped.of("/api/search")[1:]
        for match in done.answer["Result"]["Files"] or []
    ]


async def test_a_large_hidden_file_is_not_noticed(zoekt: CodeWorld) -> None:
    source = await zoekt.source()
    mine = {b"mine.txt": b"nothing of that\n", b"numbers.txt": b"7,0 and 0,0\n"}
    await zoekt.repository(source, 1, mine)
    await zoekt.index(source)
    texts = ("0,0", "0", ",", "0,0,0")
    alone = {text: await zoekt.find(text, source) for text in texts}
    assert [len(alone[text].hits) for text in texts] == [1, 1, 1, 0]
    await zoekt.repository(source, 2, {b"hidden.csv": b"0," * 524_287}, principals=(BOB,))
    await zoekt.index(source)
    assert await with_text(zoekt, "0", source) > MAX_RESPONSE_BYTES
    for text in texts:
        tapped = q.Tapped()
        found = await zoekt.find(text, source, transport=tapped)
        assert serialise(found) == serialise(alone[text])
        assert len(tapped.of("/api/search")[0].received) < 5000
        assert set(asked_for_lines(tapped)) <= {"numbers.txt"}
    # The one who may see it has it, with lines, although every second byte matches.
    (hit,) = (await zoekt.find("0,0,0", source, who=q.bob())).hits
    assert hit.lines[0].text.startswith("0,0,0")


async def test_a_hidden_secret_cannot_be_read_by_filling_the_answer(zoekt: CodeWorld) -> None:
    """The caller fills an answer with text to just under its bound with own files that hold every
    guess of the next character of a secret in a file they may not see."""
    guesses = [f"api_key = 7f{digit}" for digit in HEX]
    line = " ".join(guesses).encode()

    def own(padding: int) -> dict[bytes, bytes]:
        each, rest = divmod(padding, 13)
        return {
            b"pad/%02d.txt" % n: line + b"x" * (each + (rest if n == 0 else 0)) + b"\n"
            for n in range(13)
        }

    trial, source = await zoekt.source(), await zoekt.source()
    padding = 12_400_000
    await zoekt.repository(trial, 1, own(padding))
    await zoekt.index(trial)
    room = MAX_RESPONSE_BYTES - await with_text(zoekt, guesses[0], trial)
    await zoekt.repository(source, 1, own(padding + (room - 600) * 3 // 4))
    await zoekt.index(source)
    alone = [await zoekt.find(guess, source) for guess in guesses]
    assert [len(found.hits) for found in alone] == [13] * 16
    secret = {b"secret/config.ini": b"api_key = 7fc31d\n"}
    await zoekt.repository(source, 2, secret, principals=(BOB,))
    await zoekt.index(source)
    # The attack as it was: only the right guess passes the bound.
    over = [g for g in guesses if await with_text(zoekt, g, source) > MAX_RESPONSE_BYTES]
    assert over == ["api_key = 7fc"]
    for guess, before in zip(guesses, alone, strict=True):
        assert serialise(await zoekt.find(guess, source)) == serialise(before)


async def test_a_large_ordinary_hidden_corpus_changes_nothing(zoekt: CodeWorld) -> None:
    """Hidden files of ordinary code, with tens of thousands of matches, and long paths."""
    source = await zoekt.source()
    await zoekt.repository(source, 1, {b"mine.py": b"def f(self): pass\n"})
    await zoekt.index(source)
    alone = await zoekt.find("self", source)
    assert [line.text for line in alone.hits[0].lines] == ["def f(self): pass"]
    line = b"        self.field_%d = compute(argument_%d, another_argument)  # synthetic\n"
    text = b"".join(line % (n, n) for n in range(200))
    long = b"/".join([b"<" * 200] * 3)
    hidden = {b"lib/%s/m%03d.py" % (long, n): text for n in range(240)}
    await zoekt.repository(source, 2, hidden, principals=(BOB,))
    await zoekt.index(source)
    assert await with_text(zoekt, "self", source) > MAX_RESPONSE_BYTES
    tapped = q.Tapped()
    found = await zoekt.find("self", source, transport=tapped)
    assert serialise(found) == serialise(alone)
    assert asked_for_lines(tapped) == ["mine.py"]
    names = tapped.of("/api/search")[0]
    assert len(names.answer["Result"]["Files"]) == 1
    # For the one who may see them all, the names alone stay far below the bound.
    tapped = q.Tapped()
    assert (await zoekt.find("self", source, who=q.bob(), limit=1, transport=tapped)).more
    names = tapped.of("/api/search")[0]
    assert len(names.answer["Result"]["Files"]) == 240
    assert len(names.received) < MAX_RESPONSE_BYTES // 2


async def test_the_lines_are_those_of_exactly_the_file(zoekt: CodeWorld) -> None:
    """Of a file whose path only nearly matches, nothing is shown in its place."""
    source = await zoekt.source()
    paths = ["mine.txt", "MINE.txt", "Mine.txt", "a\nmine.txt", "mine.txt\na", "mineXtxt"]
    paths += ["a/mine.txt", 'q"uote', "back\\slash", r"\Qx.y\E", "x.y", "(a|b)*.txt", "[a-z]", "^$"]
    paths += ["å/日本", "or", ".txt", "a\nb", "a", "case:yes"]
    # Zoekt ranks a match inside a word lower, so a twin that is matched too comes before the first.
    files = {path: b"a NEEDLE %d\n" % n for n, path in enumerate(paths)}
    files["mine.txt"] = b"noneedles 0\n"
    made = await shard(zoekt, source, 1, files, files)
    await zoekt.until(source, {"r1": made.snapshot})
    found = await zoekt.find("needle", source)  # in any case: `case:yes` is that of the paths
    assert {hit.asset.id: [line.text for line in hit.lines] for hit in found.hits} == {
        made.assets[path]: [content.decode().removesuffix("\n")] for path, content in files.items()
    }
    assert len((await zoekt.find("NEEDLE", source)).hits) == len(files) - 1
    assert (await zoekt.find("Needle", source)).hits == ()


async def scripted_pair(code: CodeWorld) -> tuple[UUID, dict[str, Any], dict[str, Any]]:
    """A source with a hidden and a visible file, and Zoekt's entry for each."""
    source = await code.source()
    await code.repository(source, 1, {b"hidden.txt": b"needle\n"}, principals=(BOB,))
    await code.repository(source, 2, {b"mine.txt": b"needle\n"})
    await code.run(source, c.scripted())
    found = []
    for repo, name in ((1, "hidden.txt"), (2, "mine.txt")):
        snapshot = await code.newest(source, repo)
        assert snapshot is not None
        found.append(c.file_match(c.repository_name(source, repo), snapshot, name))
    return source, found[0], found[1]


def then(names: dict[str, Any], lines: httpx.Response) -> q.Tapped:
    """A Zoekt that gives ``names`` to the first search and ``lines`` to every other."""
    first = [httpx.Response(200, content=json.dumps(names))]
    listed = {file["Repository"]: file["Version"] for file in names["Result"]["Files"]}
    return c.searching(listed, lambda _: first.pop() if first else lines)


async def test_lines_are_asked_for_verified_files_only(code: CodeWorld) -> None:
    source, hidden, mine = await scripted_pair(code)
    tapped = c.scripted(c.answer(hidden, mine))
    assert len((await code.find("needle", source, transport=tapped)).hits) == 1
    names, lines = tapped.of("/api/search")
    assert "ChunkMatches" not in names.request["Opts"]
    assert "mine" in lines.request["Q"]
    assert "hidden" not in lines.request["Q"]
    only = c.scripted(c.answer(hidden))
    assert await code.find("needle", source, transport=only) == EMPTY
    assert only.of("/api/search") == []  # nothing to ask for


async def test_a_failure_while_lines_are_read_is_one_fixed_error(code: CodeWorld) -> None:
    source, _, mine = await scripted_pair(code)
    broken = c.answer({**mine, "ChunkMatches": ["LEAK-CANARY-1"]})
    cases = {
        CodeIndexUnavailable: [httpx.Response(500, content=b"LEAK-CANARY-1")],
        CodeIndexRejected: [
            httpx.Response(200, content=b"LEAK-CANARY-1"),
            httpx.Response(200, json=broken),
        ],
    }
    for expected, given in cases.items():
        for response in given:
            with pytest.raises(expected) as caught:
                await code.find("needle", source, transport=then(c.answer(mine), response))
            assert str(caught.value) == expected.text
            assert caught.value.__context__ is None


async def test_lines_of_another_version_are_not_shown(code: CodeWorld) -> None:
    """Zoekt loads a newer shard between the two requests."""
    source, hidden, mine = await scripted_pair(code)
    for other in ({**mine, "Version": "0" * 64}, hidden, {**mine, "FileName": "Mine.txt"}):
        tapped = then(c.answer(mine), httpx.Response(200, json=c.answer(other)))
        found = await code.find("needle", source, transport=tapped)
        assert (found.hits, found.more) == ((), False)
        assert len(tapped.of("/api/search")) == 2


async def test_a_file_without_lines_is_not_counted_as_more(code: CodeWorld) -> None:
    source, _, mine = await scripted_pair(code)
    await code.repository(source, 3, {b"other.txt": b"needle\n"})
    await code.run(source, c.scripted())
    other = c.file_match(
        c.repository_name(source, 3), await code.newest(source, 3) or "", "other.txt"
    )
    for lines, more in (([mine], False), ([mine, other], True)):
        tapped = then(c.answer(mine, other), httpx.Response(200, json=c.answer(*lines)))
        found = await code.find("needle", source, limit=1, transport=tapped)
        assert ([hit.asset.path for hit in found.hits], found.more) == (
            ["acme/widgets/mine.txt"],
            more,
        )
