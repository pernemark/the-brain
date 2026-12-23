"""The leak tests of code search (M08-5 criteria 6 and 9). Synthetic data only.

Every file alice may not see carries a canary in its path, content and repository name. The
catalog changes after indexing without another job, so Zoekt still offers those files.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

import httpx
import pytest

from brain.search.code_results import CodeResults
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable
from tests.permissions.leak.harness import serialise
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY"
EMPTY = CodeResults((), False, None)
Change = Callable[[CodeWorld, UUID, UUID], Awaitable[object]]


async def _retire(code: CodeWorld, source: UUID, asset: UUID) -> None:
    rows = await code.rows(
        "INSERT INTO collections (source_id, external_id, name, retired_at) "
        "VALUES (%s, %s, 'synthetic', now()) RETURNING id",
        source,
        f"repo/{asset}",
    )
    await code.execute("UPDATE assets SET collection_id = %s WHERE id = %s", rows[0][0], asset)


async def _no_evidence(code: CodeWorld, source: UUID, asset: UUID) -> None:
    await code.execute("UPDATE assets SET current_evidence_id = NULL WHERE id = %s", asset)


async def _deleted(code: CodeWorld, source: UUID, asset: UUID) -> None:
    await code.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", asset)


async def _stale(code: CodeWorld, source: UUID, asset: UUID) -> None:
    await code.execute(
        "WITH e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "VALUES (%s, 'known', %s, now() - interval '2 days') RETURNING id, asset_id) "
        "UPDATE assets SET current_evidence_id = e.id FROM e WHERE assets.id = e.asset_id",
        asset,
        [ALICE],
    )


CHANGES: dict[str, Change] = {
    "not granted": lambda code, _, asset: code.grant(asset, (BOB,)),
    "revoked": lambda code, _, asset: code.grant(asset, ()),
    "unknown": lambda code, _, asset: code.grant(asset, (), "unknown"),
    "error": lambda code, _, asset: code.grant(asset, (), "error"),
    "stale": _stale,
    "no evidence": _no_evidence,
    "deleted": _deleted,
    "retired collection": _retire,
}


def canary(number: int) -> bytes:
    return b"%s-%03d" % (CANARY.encode(), number)


@pytest.fixture
def records(caplog: pytest.LogCaptureFixture) -> Callable[[], str]:
    """Everything logged at DEBUG, with the arguments and extra fields of each record."""
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "brain"):
        caplog.set_level(logging.DEBUG, logger=name)
    return lambda: caplog.text + " ".join(str(record.__dict__) for record in caplog.records)


async def test_hidden_files_change_nothing_in_the_answer(
    zoekt: CodeWorld, records: Callable[[], str]
) -> None:
    source, off = await zoekt.source(), await zoekt.source()
    shown = {b"shown/a.txt": b"the needle\n", b"shown/b.txt": b"a needle\n"}
    await zoekt.repository(source, 1, shown)
    await zoekt.index(source)
    alone = await zoekt.find("needle", source, off)
    assert len(alone.hits) == 2
    hidden = {
        case: (b"%s/x.txt" % canary(number), b"needle %s\n" % canary(number))
        for number, case in enumerate(CHANGES)
    }
    ids = await zoekt.repository(source, 2, dict(hidden.values()), full=f"acme/{CANARY}-900")
    disabled = {b"%s.txt" % canary(800): b"needle %s\n" % canary(801)}
    await zoekt.repository(off, 1, disabled, full=f"acme/{CANARY}-901")
    await zoekt.index(source)
    await zoekt.index(off)
    everything = await zoekt.find("needle", source, off)
    assert len(everything.hits) == 2 + len(hidden) + 1  # Zoekt offers each of them
    for case, change in CHANGES.items():
        await change(zoekt, source, ids[hidden[case][0]])
    await zoekt.execute("UPDATE sources SET enabled = false WHERE id = %s", off)
    found = await zoekt.find("needle", source, off)
    # Zoekt's order may follow files nobody sees (the M08-5 follow-ups): the rest is equal.
    assert (found.more, found.fresh_until) == (alone.more, alone.fresh_until)
    assert sorted(map(serialise, found.hits)) == sorted(map(serialise, alone.hits))
    only_hidden = await zoekt.find(CANARY, source, off)
    assert serialise(only_hidden) == serialise(EMPTY)
    for text in (serialise(found), repr(found), repr(found.hits), records()):
        assert CANARY not in text


@pytest.mark.parametrize("case", CHANGES)
async def test_each_hidden_case_answers_like_no_match(
    code: CodeWorld, case: str, records: Callable[[], str]
) -> None:
    """In a repository of its own, and beside a file alice may see: there it takes that file with
    it, whatever it holds, and nothing outside its repository changes."""
    source = await code.source()
    path = b"%s.txt" % canary(1)
    files = {path: b"needle\n", b"beside.txt": b"needle\n"}
    made = await code.repository(source, 1, files, full=f"acme/{CANARY}-2")
    await code.repository(source, 2, {b"mine.txt": b"needle\n"})
    alone = await code.repository(source, 3, {path: b"needle\n"}, full=f"acme/{CANARY}-3")
    await code.run(source, c.scripted())
    snapshots = {repo: await code.newest(source, repo) or "" for repo in (1, 2, 3)}
    found = [
        c.file_match(c.repository_name(source, repo), snapshots[repo], name, c.chunk(text + b"\n"))
        for repo, name, text in (
            (2, "mine.txt", b"needle"),
            (1, path.decode(), canary(3)),
            (1, "beside.txt", b"needle"),
            (3, path.decode(), canary(3)),
        )
    ]
    without = await code.find("needle", source, transport=c.scripted(c.answer(found[0])))
    assert len(without.hits) == 1
    seen = await code.find("needle", source, transport=c.scripted(c.answer(*found)))
    assert len(seen.hits) == 4
    assert CANARY not in repr(seen) + repr(seen.hits) + repr([hit.lines for hit in seen.hits])
    await CHANGES[case](code, source, made[path])
    await CHANGES[case](code, source, alone[path])
    tapped = c.scripted(c.answer(*found))
    after = await code.find("needle", source, transport=tapped)
    assert serialise(after) == serialise(without)
    names = tapped.of("/api/search")[0].request["Q"]
    assert c.repository_name(source, 2) in names
    assert not any(c.repository_name(source, repo) in names for repo in (1, 3))
    nobody = await code.find("needle", source, who=q.person(), transport=c.scripted(c.answer()))
    assert nobody == EMPTY
    assert CANARY not in records()


async def test_a_hidden_file_zoekt_was_not_asked_for_leaves_no_trace(
    code: CodeWorld, records: Callable[[], str]
) -> None:
    source = await code.source()
    await code.repository(source, 1, {b"a.txt": b"needle\n"})
    path = b"%s.txt" % canary(1)
    await code.repository(source, 2, {path: b"needle\n"}, principals=(BOB,))
    await code.run(source, c.scripted())
    offered = [
        c.file_match(c.repository_name(source, repo), await code.newest(source, repo) or "", name)
        for repo, name in ((1, "a.txt"), (1, path.decode()), (2, path.decode()))
    ]
    found = await code.find("needle", source, transport=c.scripted(c.answer(*offered)))
    assert [hit.asset.path for hit in found.hits] == ["acme/widgets/a.txt"]
    assert CANARY not in serialise(found) + records()


async def test_failures_of_zoekt_leak_nothing(code: CodeWorld, records: Callable[[], str]) -> None:
    source = await code.source()
    await code.repository(source, 1, {b"a.txt": b"needle\n"})
    await code.run(source, c.scripted())
    served = {c.repository_name(source, 1): await code.newest(source, 1) or ""}
    mark = CANARY.encode()

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(CANARY)

    handlers = {
        CodeIndexUnavailable: [down, lambda _: httpx.Response(500, content=mark)],
        CodeIndexRejected: [
            lambda _: httpx.Response(400, content=mark),
            lambda _: httpx.Response(200, content=mark),
            lambda _: httpx.Response(200, content=b"[" * 100_000 + mark),
            lambda _: httpx.Response(200, content=mark * 1_600_000),
            lambda _: httpx.Response(200, json=c.answer({"FileName": CANARY})),
        ],
    }
    for expected, given in handlers.items():
        # From the first list call on, and from the first search on.
        transports: list[httpx.AsyncBaseTransport] = [c.failing(handler) for handler in given]
        transports += [c.searching(served, handler).inner for handler in given]
        for transport in transports:
            with pytest.raises(expected) as caught:
                await code.find("needle", source, transport=transport)
            assert str(caught.value) == expected.text
            assert caught.value.__cause__ is None
            assert caught.value.__context__ is None
    assert CANARY not in records()


async def test_the_job_logs_no_path_or_content(code: CodeWorld, records: Callable[[], str]) -> None:
    source = await code.source()
    path = b"%s.txt" % canary(1)
    await code.repository(source, 1, {path: canary(2)}, full=f"acme/{CANARY}-3")
    await code.add(source, 1, canary(4), b"never pushed")  # the mirror lacks it
    await code.run(source, c.scripted())
    assert len(code.requests(source)) == 1
    assert CANARY not in records()
