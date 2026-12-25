"""Measure what the ``branch:`` atoms of the snapshots cost in Zoekt (M08-25). Synthetic data only.

    PYTHONPATH=. uv run python scripts/dev/snapshot_atoms_measure.py DIR SECONDS SIZE=CONTAINER...

``DIR`` is the directory that ``snapshot_atoms_corpus.py`` filled. Each ``CONTAINER`` is a running
pinned Zoekt web server over ``DIR/index-SIZE``, with port 6070 published on 127.0.0.1. Rounds are
added to ``DIR/results.jsonl`` until there are :data:`ROUNDS` or ``SECONDS`` are over, after one
round that is not kept. Each round runs every size, word, operation and query text once, in mixed
order, and then asks both texts for every matching file and compares the answers.

The text without the atoms is ``names_query`` without its inner brackets, in this process only.
Zoekt's CPU is that of its container's cgroup, read when it has come to rest before and after.

For M08-29, what step 1 asks each group for, over the same corpus::

    ... snapshot_atoms_measure.py shares OUT PART DIR SECONDS SIZE=CONTAINER...
    ... snapshot_atoms_measure.py count

``PART`` is ``step`` (step 1: each margin and, at 3,000, the dearest case of each), ``margin``
(the four cells that choose the margin, at 3,000) or ``search`` (``search_code``). ``before`` asks
each group once for the whole budget, as M08-22 built it; a number is the margin of M08-29.
``count`` prints the dearest case of each margin, without a service.

For M08-28, the form in which paths are checked and ids travel in the selection of the repositories.
``POSTGRES`` is the server's container, for its CPU; ``before`` is the text form and the check of
every path, as M08-26 built them, ``after`` is the code as it stands::

    ... snapshot_atoms_measure.py profile DIR POSTGRES
    ... snapshot_atoms_measure.py selection OUT DIR SECONDS POSTGRES [CALLER...]
    ... snapshot_atoms_measure.py search OUT DIR SECONDS POSTGRES SIZE=CONTAINER...
    ... snapshot_atoms_measure.py documents DIR URL ALIAS
    ... snapshot_atoms_measure.py combined OUT DIR SECONDS POSTGRES 3000=CONTAINER URL ALIAS
    ... snapshot_atoms_measure.py memory DIR VARIANT CALLER
    ... snapshot_atoms_measure.py table OUT

``selection`` needs no Zoekt and takes the 3,000 repositories; its callers are alice, who may read
all, carol, who may read a tenth, and bob, who may read nothing. ``corpus.json`` may name a database
of its own for a size, under ``databases``. ``documents`` writes one document for each file into a
plain OpenSearch at ``URL``, as the index job does, for ``combined``, the search over both.
``memory`` prints the peak of one selection over the idle process; each run needs a new process.
"""

from __future__ import annotations

import asyncio
import contextlib
import cProfile
import io
import json
import logging
import math
import os
import pstats
import random
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from tests.search import query_support as q
from tests.search.code_corpus import BROAD, WORD
from tests.search.support import Connections

from brain.config import Settings
from brain.permissions.hit_verification import Hit
from brain.permissions.index_terms import terms_for_assets
from brain.search import code_items_policy as items
from brain.search import code_manifest as manifest
from brain.search import code_search, zoekt_client
from brain.search import index_mapping_policy as mapping
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_query_policy as query
from brain.search.bulk_calc import Action, doc_id
from brain.search.chunks_calc import title_of
from brain.search.combined_search import search as combined_search
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import CodeIndexUnavailable
from brain.search.zoekt_client import NAMES_GROUP, ZoektClient

ROUNDS = 20
WORDS = {"rare": WORD, "broad": BROAD}
# Further words of M08-29: in the 1,111 repositories whose number begins with 1, which stand side
# by side in the order of names, and in the 111 whose number begins with 29.
SHARES_WORDS = WORDS | {"third": f"{BROAD} 1", "few": f"{BROAD} 29"}
# A margin so large that each group is asked once, for the whole budget.
BEFORE = 1_000_000
MARGINS = {"before": BEFORE, "2": 2, "3": 3}
TEXTS = ("with", "without")
OPERATIONS = ("step 1", "search_code")
_WITH = query.names_query


def without_atoms(text: str, asked: Mapping[str, str]) -> str:
    """Today's text of step 1 with the snapshot atoms left out."""
    full = _WITH(text, asked)
    head = full[: full.rindex(" (branch:")]
    assert head.endswith(" case:auto"), "the text of step 1 has changed"
    return f"{head})"


def use(text: str) -> None:
    query.names_query = without_atoms if text == "without" else _WITH


def docker(*words: str) -> str:
    return subprocess.check_output(["docker", *words], text=True).strip()


class Container:
    """The CPU that the cgroup of a container has used."""

    def __init__(self, container: str) -> None:
        found = docker("inspect", "-f", "{{.Id}}", container)
        v1 = Path(f"/sys/fs/cgroup/cpuacct/docker/{found}/cpuacct.usage")
        self.usage = v1 if v1.exists() else Path(f"/sys/fs/cgroup/docker/{found}/cpu.stat")

    def cpu(self) -> float:
        words = self.usage.read_text().split()
        if len(words) == 1:
            return int(words[0]) / 1e9
        return int(words[words.index("usage_usec") + 1]) / 1e6

    async def rest(self) -> float:
        """Its CPU once it has used none to speak of for 0.3 s: a search that was cut off may
        still be running."""
        before = self.cpu()
        while True:
            await asyncio.sleep(0.3)
            now = self.cpu()
            if now - before < 0.006:
                return now
            before = now


class Zoekt(Container):
    """One web server and its address."""

    def __init__(self, container: str) -> None:
        super().__init__(container)
        self.url = "http://" + docker("port", container, "6070").splitlines()[0]


class Spread:
    """The seconds of the parts of one ``search_code``, by wrapping the functions it calls. Who
    renames or moves one of them in the search changes :meth:`on`."""

    def __init__(self) -> None:
        self.parts: dict[str, float] = {}

    @contextlib.contextmanager
    def on(self) -> Iterator[None]:
        saved: list[tuple[Any, str, Any]] = []
        sets = iter(("first files: set read", "manifests: set read"))

        def wrap(owner: Any, name: str, part: Callable[[], str]) -> None:
            inner: Callable[..., Awaitable[Any]] = getattr(owner, name)

            async def timed(*args: Any, **kwargs: Any) -> Any:
                label, started = part(), time.monotonic()
                try:
                    return await inner(*args, **kwargs)
                finally:
                    spent = time.monotonic() - started
                    self.parts[label] = self.parts.get(label, 0.0) + spent

            saved.append((owner, name, inner))
            setattr(owner, name, timed)

        wrap(manifest, "first_files", lambda: "first files")
        wrap(code_search, "whole_sets", lambda: next(sets))
        wrap(manifest, "complete", lambda: "manifests")
        wrap(ZoektClient, "served", lambda: "list")
        wrap(ZoektClient, "candidates", lambda: "step 1")
        wrap(manifest, "rows", lambda: "rows of the candidates")
        wrap(code_search, "verify_hits", lambda: "verification")
        wrap(ZoektClient, "lines", lambda: "lines")
        try:
            yield
        finally:
            for owner, name, inner in saved:
                setattr(owner, name, inner)


class Corpus:
    """One size: its source, its web server and the repositories with their snapshots."""

    def __init__(self, database: str, source: UUID, zoekt: Zoekt) -> None:
        self.connect, self.source, self.zoekt = Connections(database), source, zoekt
        self.client = ZoektClient(Settings(zoekt_url=zoekt.url))
        self.asked: dict[str, str] = {}

    async def load(self, size: int) -> None:
        async with self.connect() as conn:
            rows = await conn.execute(
                b"SELECT repo_key, snapshot FROM code_index_snapshots WHERE source_id = %s",
                (self.source,),
            )
            self.asked = {
                query.repository_name(self.source, str(key)): str(snapshot)
                for key, snapshot in await rows.fetchall()
            }
        served = await self.client.served(self.asked)
        assert len(self.asked) == size == len(served), (size, len(self.asked), len(served))

    async def step_one(self, word: str) -> list[str]:
        found = await self.client.candidates(word, self.asked)
        return sorted(f"{one.repository} {one.version} {one.name}" for one in found)

    async def search(self, word: str, form: Callable[[Any], Any] = lambda conn: conn) -> list[str]:
        subject = q.alice()
        async with self.connect() as made:
            conn = form(made)
            found = await code_search.search_code(
                conn,
                subject,
                q.scope(subject, self.source),
                word,
                limit=50,
                freshness=q.DAY,
                client=self.client,
            )
        return [str(hit.asset.id) for hit in found.hits]

    async def counted(self, word: str, asked: Mapping[str, str]) -> tuple[list[str], int, int]:
        """Step 1 over ``asked``: what it found, its requests and the names they brought."""
        requests, names, inner = 0, 0, self.client._call

        async def call(path: str, body: dict[str, Any], deadline: float | None = None) -> object:
            nonlocal requests, names
            answer: Any = await inner(path, body, deadline)
            requests, names = requests + 1, names + len(answer["Result"]["Files"] or [])
            return answer

        self.client._call = call  # type: ignore[method-assign]
        try:
            found = await self.client.candidates(word, asked)
        finally:
            self.client._call = inner  # type: ignore[method-assign]
        return sorted(f"{one.repository} {one.name}" for one in found), requests, names

    async def every(self, word: str) -> set[str]:
        """Every file that step 1's requests match, with no bound on their number."""
        names = sorted(self.asked)
        found: set[str] = set()
        options = {"MaxDocDisplayCount": 10_000_000, "TotalMaxMatchCount": 10_000_000}
        options["ShardMaxMatchCount"] = 10_000_000
        async with httpx.AsyncClient(
            base_url=self.zoekt.url, trust_env=False, timeout=120
        ) as client:
            for first in range(0, len(names), NAMES_GROUP):
                part = {name: self.asked[name] for name in names[first : first + NAMES_GROUP]}
                body = {"Q": query.names_query(word, part), "Opts": options}
                answer = (await client.post("/api/search", json=body)).raise_for_status().json()
                for one in answer["Result"]["Files"] or []:
                    found.add(f"{one['Repository']} {one['Version']} {one['FileName']}")
        return found


async def one_run(corpus: Corpus, operation: str, word: str) -> tuple[dict[str, Any], list[str]]:
    spread, cut, found = Spread(), False, []
    cpu = await corpus.zoekt.rest()
    load = os.getloadavg()[0]
    started = time.monotonic()
    try:
        if operation == "step 1":
            found = await corpus.step_one(word)
        else:
            with spread.on():
                found = await corpus.search(word)
    except CodeIndexUnavailable:
        cut = True
    wall = time.monotonic() - started
    cpu = await corpus.zoekt.rest() - cpu
    record = {"wall": wall, "cpu": cpu, "cut": cut, "files": len(found), "load": load}
    return record | {"parts": spread.parts}, found


async def one_round(number: int, corpora: Mapping[str, Corpus]) -> list[dict[str, Any]]:
    cells = [(s, w, o, t) for s in corpora for w in WORDS for o in OPERATIONS for t in TEXTS]
    random.Random(number).shuffle(cells)
    records: list[dict[str, Any]] = []
    given: dict[tuple[str, str, str, str], list[str]] = {}
    for size, word, operation, text in cells:
        use(text)
        record, found = await one_run(corpora[size], operation, WORDS[word])
        cell = {"round": number, "size": size, "word": word, "operation": operation, "text": text}
        records.append(cell | record)
        if not record["cut"]:
            given[size, word, operation, text] = found
    for size, corpus in corpora.items():
        for word in WORDS:
            every: dict[str, set[str]] = {}
            for text in TEXTS:
                use(text)
                every[text] = await corpus.every(WORDS[word])
            same: dict[str, Any] = {"every file": every["with"] == every["without"]}
            for operation in OPERATIONS:
                pair = [given.get((size, word, operation, text)) for text in TEXTS]
                if None not in pair:
                    same[operation] = pair[0] == pair[1]
            cell = {"round": number, "size": size, "word": word, "same": same}
            records.append(cell | {"files": len(every["with"])})
    use("with")
    return records


def names_that_come(with_word: int, others: int, margin: int) -> tuple[int, int, int]:
    """The dearest case of M08-29 by its rule, without a service: ``with_word`` repositories with
    20 files of the word, then ``others`` without it. The groups, those asked again, and the names
    that all requests bring."""
    size, budget = NAMES_GROUP, zoekt_client.CANDIDATE_BUDGET
    every = with_word + others
    groups = -(-every // size)
    bound = budget * -(-every // zoekt_client.GROUP)
    held = [20 * max(0, min(size, with_word - first)) for first in range(0, every, size)]
    share = answers.first_share(bound, groups, budget, margin)
    sent = [min(share, files) for files in held]
    again = answers.asked_again(sent, sent, share, bound, budget)
    return groups, len(again), sum(sent) + sum(min(n, held[g]) for g, n in again.items())


def dearest(margin: int) -> tuple[int, int]:
    """The repositories with the word and the others for which the most names come."""
    ones = [*range(50, 1111, 50), 1111]
    rest = [*range(0, 1889, 50), 1889]
    cases = ((with_word, others) for with_word in ones for others in rest)
    return max(cases, key=lambda case: names_that_come(case[0], case[1], margin)[2])


def subset(asked: Mapping[str, str], with_word: int, others: int) -> dict[str, str]:
    ordered = sorted(asked)
    ones = [name for name in ordered if name.rsplit("-r", 1)[1].startswith("1")]
    rest = [name for name in ordered if name.rsplit("-r", 1)[1][0] != "1"]
    return {name: asked[name] for name in ones[:with_word] + rest[:others]}


async def shares_run(corpus: Corpus, operation: str, word: str, asked: Mapping[str, str]) -> Any:
    zoekt = await corpus.zoekt.rest()
    load, cut, requests, names = os.getloadavg()[0], False, 0, 0
    found: list[str] = []
    started, python = time.monotonic(), time.process_time()
    try:
        if operation == "step 1":
            found, requests, names = await corpus.counted(word, asked)
        else:
            found = await corpus.search(word)
    except CodeIndexUnavailable:
        cut = True
    wall, python = time.monotonic() - started, time.process_time() - python
    zoekt = await corpus.zoekt.rest() - zoekt
    record = {"wall": wall, "python": python, "zoekt": zoekt, "load": load, "cut": cut}
    return record | {"requests": requests, "names": names, "files": len(found)}, found


async def shares_round(number: int, part: str, corpora: Mapping[str, Corpus]) -> list[Any]:
    # By cell: size, operation, word, variant and the repositories asked about.
    cells: list[tuple[str, str, str, str, dict[str, str]]] = []
    for size, corpus in corpora.items():
        for word in SHARES_WORDS:
            variants = ("before", "3") if part == "search" else MARGINS
            operation = "search_code" if part == "search" else "step 1"
            cells += [(size, operation, word, one, corpus.asked) for one in variants]
        if part != "search" and size == "3000":
            for margin in ("2", "3"):
                few = subset(corpus.asked, *dearest(int(margin)))
                cells.append((size, "step 1", f"dearest of {margin}", margin, few))
                cells.append((size, "step 1", f"dearest of {margin}", "before", few))
                cells.append((size, "step 1", f"broad over that of {margin}", "before", few))
    if part == "margin":  # each margin's broad word and dearest case
        cells = [c for c in cells if c[0] == "3000" and c[3] in ("2", "3")]
        cells = [c for c in cells if c[2] == "broad" or c[2].startswith("dearest")]
    random.Random(number).shuffle(cells)
    records, built = [], zoekt_client.NAMES_MARGIN
    given: dict[tuple[str, str, str], dict[str, list[str]]] = {}
    for size, operation, word, variant, asked in cells:
        vars(zoekt_client)["NAMES_MARGIN"] = MARGINS[variant]
        kind = word.split()[0]
        text = SHARES_WORDS.get(kind, SHARES_WORDS["third"])  # the dearest case is the third's
        record, found = await shares_run(corpora[size], operation, text, asked)
        cell = {"round": number, "size": size, "operation": operation, "word": word}
        records.append(cell | {"variant": variant} | record)
        given.setdefault((size, operation, word), {})[variant] = found
    vars(zoekt_client)["NAMES_MARGIN"] = built
    for (size, operation, word), found_by in given.items():
        if len(found_by) > 1 and "before" in found_by:
            same = all(one == found_by["before"] for one in found_by.values())
            cell = {"round": number, "size": size, "operation": operation, "word": word}
            records.append(cell | {"same": same})
    return records


async def shares(out: Path, part: str, directory: Path, seconds: float, servers: Any) -> None:
    end = time.monotonic() + seconds
    corpora = await opened(directory, servers)
    kept = out.read_text().splitlines() if out.exists() else []
    done = len({json.loads(line)["round"] for line in kept})
    started = time.monotonic()
    await shares_round(-1, part, corpora)  # not kept
    longest = time.monotonic() - started
    while done < ROUNDS and time.monotonic() + longest < end:
        started = time.monotonic()
        records = await shares_round(done, part, corpora)
        with out.open("a") as written:
            written.writelines(json.dumps(record) + "\n" for record in records)
        done += 1
        longest = max(longest, time.monotonic() - started)
        print(f"round {done} of {ROUNDS}: {time.monotonic() - started:.0f} s", flush=True)
    for corpus in corpora.values():
        await corpus.client.aclose()


async def opened(directory: Path, servers: Mapping[str, str]) -> dict[str, Corpus]:
    made = json.loads((directory / "corpus.json").read_text())
    corpora: dict[str, Corpus] = {}
    for size, container in servers.items():
        source = UUID(made["sources"][size])
        database = made.get("databases", {}).get(size, made["database"])
        corpora[size] = Corpus(database, source, Zoekt(container))
        await corpora[size].load(int(size))
    return corpora


async def run(directory: Path, seconds: float, servers: dict[str, str]) -> None:
    end = time.monotonic() + seconds
    corpora = await opened(directory, servers)
    results = directory / "results.jsonl"
    kept = results.read_text().splitlines() if results.exists() else []
    done = len({json.loads(line)["round"] for line in kept})
    started = time.monotonic()
    await one_round(-1, corpora)  # not kept: the shards are read into memory
    longest = time.monotonic() - started
    while done < ROUNDS and time.monotonic() + longest < end:
        started = time.monotonic()
        records = await one_round(done, corpora)
        with results.open("a") as out:
            out.writelines(json.dumps(record) + "\n" for record in records)
        done += 1
        longest = max(longest, time.monotonic() - started)
        print(f"round {done} of {ROUNDS}: {time.monotonic() - started:.0f} s", flush=True)
    for corpus in corpora.values():
        await corpus.client.aclose()


# --- M08-28: the form of the ids and the check of the paths --------------------------------------

_NAME_OF = items.name_of
VARIANTS = ("before", "after")
SEARCHERS = {"alice": q.alice(), "carol": q.person("github:user/carol"), "bob": q.bob()}
MEANS = ("wall", "python", "postgres", "load")
Run = Callable[[], Awaitable[tuple[dict[str, Any], Any]]]


def every_path_checked(escaped: str) -> str | None:
    """``name_of`` as it was before M08-28."""
    path = items._unescape(escaped)
    if path is None or items.escape(path) != escaped:
        return None
    return items.archive_name(path)


class AsText:
    """A connection on which every parameter and result travels as text, as before M08-28."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self.conn, name)

    async def execute(self, sql: Any, params: Any = None, **options: Any) -> Any:
        options.pop("binary", None)
        return await self.conn.execute(sql.replace(b"%b", b"%s"), params, **options)


@contextlib.contextmanager
def built(variant: str) -> Iterator[Callable[[Any], Any]]:
    """The code of ``variant``, and what a connection passes through."""
    if variant == "after":
        yield lambda conn: conn
        return
    vars(items)["name_of"] = every_path_checked
    try:
        yield AsText
    finally:
        vars(items)["name_of"] = _NAME_OF


async def select(conn: Any, source: UUID, who: str) -> list[tuple[str, manifest.SnapshotKey]]:
    subject = SEARCHERS[who]
    caller = code_search._Caller(
        conn, subject, q.scope(subject, source), q.DAY, None, lambda: datetime.now(UTC)
    )
    found = await code_search._readable(caller, frozenset({str(source)}))
    return sorted(found, key=lambda one: (one[0], one[1].snapshot))


async def measured(
    meters: Mapping[str, Container], act: Callable[[], Awaitable[Any]]
) -> tuple[dict[str, Any], Any]:
    """The seconds of ``act``, the CPU of this process around it, and that of each container from
    rest to rest."""
    used = {name: await meter.rest() for name, meter in meters.items()}
    load, cut, found = os.getloadavg()[0], False, None
    started, python = time.monotonic(), time.process_time()
    try:
        found = await act()
    except CodeIndexUnavailable:
        cut = True
    wall, python = time.monotonic() - started, time.process_time() - python
    used = {name: await meter.rest() - used[name] for name, meter in meters.items()}
    return {"wall": wall, "python": python, **used, "load": load, "cut": cut}, found


async def alternated(
    out: Path, seconds: float, cells: Mapping[tuple[str, str, str], Callable[[str], Run]]
) -> None:
    """Rounds of every cell (size, operation, word or caller), the two variants one after the
    other in turns, until there are :data:`ROUNDS` in ``out`` or the time is over. The first round
    is not kept."""
    end = time.monotonic() + seconds
    kept = out.read_text().splitlines() if out.exists() else []
    done, longest = len({json.loads(line)["round"] for line in kept}), 0.0
    for number in range(done - 1, ROUNDS):
        if time.monotonic() + longest > end:
            break
        started, records = time.monotonic(), []
        order = list(cells)
        random.Random(number).shuffle(order)
        for place, key in enumerate(order):
            given = []
            for variant in VARIANTS if (number + place) % 2 else VARIANTS[::-1]:
                with built(variant):
                    record, found = await cells[key](variant)()
                given.append(found)
                cell = dict(zip(("size", "operation", "word"), key, strict=True))
                records.append({"round": number, **cell, "variant": variant} | record)
            records[-1]["same"] = records[-2]["same"] = given[0] == given[1]
        if number >= done:
            with out.open("a") as written:
                written.writelines(json.dumps(record) + "\n" for record in records)
            print(f"round {number + 1}: {time.monotonic() - started:.0f} s", flush=True)
        longest = max(longest, time.monotonic() - started)


def on(variant: str) -> Callable[[Any], Any]:
    return AsText if variant == "before" else lambda conn: conn


async def selections(out: Path, directory: Path, seconds: float, *rest: str) -> None:
    made = json.loads((directory / "corpus.json").read_text())
    source, meters = UUID(made["sources"]["3000"]), {"postgres": Container(rest[0])}
    async with Connections(made["database"])() as conn:

        def cell(who: str) -> Callable[[str], Run]:
            async def run(variant: str) -> tuple[dict[str, Any], Any]:
                record, found = await measured(
                    meters, lambda: select(on(variant)(conn), source, who)
                )
                return record | {"files": len(found)}, found

            return lambda variant: lambda: run(variant)

        callers = rest[1:] or ("alice",)
        await alternated(out, seconds, {("3000", "selection", who): cell(who) for who in callers})


async def searches(out: Path, directory: Path, seconds: float, *rest: str) -> None:
    corpora = await opened(directory, dict(one.split("=", 1) for one in rest[1:]))

    def cell(corpus: Corpus, word: str) -> Callable[[str], Run]:
        meters = {"postgres": Container(rest[0]), "zoekt": corpus.zoekt}

        async def run(variant: str) -> tuple[dict[str, Any], Any]:
            spread = Spread()
            with spread.on():
                record, found = await measured(meters, lambda: corpus.search(word, on(variant)))
            return record | {"files": len(found or ()), "parts": spread.parts}, found

        return lambda variant: lambda: run(variant)

    cells = {
        (size, "search_code", word): cell(corpus, text)
        for size, corpus in corpora.items()
        for word, text in WORDS.items()
    }
    await alternated(out, seconds, cells)
    for corpus in corpora.values():
        await corpus.client.aclose()


def document(asset: UUID, revision: UUID, path: str) -> dict[str, Any]:
    """The fields that the index job writes for a file of ``one_word_repositories``."""
    title = title_of(None, path)
    kind, *numbers = title.removesuffix(".txt").split("-")
    return {
        "asset_id": str(asset),
        "revision_id": str(revision),
        "chunk": 0,
        "anchors": ["lines=1"],
        "starts": [0],
        "title": title,
        "path": path,
        "headings": [],
        "body": " ".join((BROAD if kind == "broad" else WORD, *numbers)),
    }


async def documents(directory: Path, url: str, alias: str) -> None:
    """One document for each file of the 3,000 repositories."""
    made = json.loads((directory / "corpus.json").read_text())
    client = OpenSearchClient(Settings(search_url=url))
    index = mapping.generation_name(alias, None, datetime.now(UTC), "a1b2c3")
    await client.create_index(index, mapping.index_body(None, 0), exists_ok=False)
    async with Connections(made["database"])() as conn:
        cursor = await conn.execute(
            b"SELECT id, current_revision_id, path FROM assets WHERE source_id = %s ORDER BY path",
            (UUID(made["sources"]["3000"]),),
        )
        rows = await cursor.fetchall()
        for first in range(0, len(rows), 500):
            piece = rows[first : first + 500]
            terms = await terms_for_assets(conn, [row[0] for row in piece], freshness=q.DAY)
            bodies = ((row[0], document(*row) | terms[row[0]].fields()) for row in piece)
            actions = [Action("index", doc_id(asset, 0), body, 1) for asset, body in bodies]
            await client.bulk(index, actions)
    await client.refresh(index)
    async with httpx.AsyncClient(base_url=url, trust_env=False) as plain:
        change = {"actions": [{"add": {"index": index, "alias": alias}}]}
        (await plain.post("/_aliases", json=change)).raise_for_status()
    print(index, await client.count(index))
    await client.aclose()


async def combined(out: Path, directory: Path, seconds: float, *rest: str) -> None:
    postgres, server, url, alias = rest
    ((size, corpus),) = (await opened(directory, dict([server.split("=", 1)]))).items()
    client, subject = OpenSearchClient(Settings(search_url=url)), q.alice()
    meters = {"postgres": Container(postgres), "zoekt": corpus.zoekt}
    without_code: list[logging.LogRecord] = []

    def warned(record: logging.LogRecord) -> bool:
        without_code.append(record)
        return True

    logging.getLogger("brain.search.combined_search").addFilter(warned)

    def cell(word: str) -> Callable[[str], Run]:
        async def find(variant: str) -> list[str]:
            async with corpus.connect() as conn:
                found = await combined_search(
                    on(variant)(conn),
                    subject,
                    q.scope(subject, corpus.source),
                    word,
                    limit=50,
                    freshness=q.DAY,
                    documents=client,
                    alias=alias,
                    embedder=None,
                    code=corpus.client,
                )
            if without_code:  # the documents came alone
                without_code.clear()
                raise CodeIndexUnavailable
            return [str(hit.facts.asset.id) for hit in found.hits]

        async def run(variant: str) -> tuple[dict[str, Any], Any]:
            record, found = await measured(meters, lambda: find(variant))
            return record | {"files": len(found or ())}, found

        return lambda variant: lambda: run(variant)

    cells = {(size, "combined", word): cell(text) for word, text in WORDS.items()}
    await alternated(out, seconds, cells)
    await client.aclose()
    await corpus.client.aclose()


async def profile(directory: Path, postgres: str) -> None:
    """The selection, the rows of the candidates and their verification, by function: seconds of
    CPU of this process."""
    made = json.loads((directory / "corpus.json").read_text())
    source, meter, subject = UUID(made["sources"]["3000"]), Container(postgres), q.alice()
    async with Connections(made["database"])() as conn:
        found = await select(conn, source, "alice")
        named = [(key, f"file-{key.repo_key[1:]}.txt") for _, key in found]
        rows = await manifest.rows(conn, named)
        hits = [Hit(row.asset_id, row.archived, None) for row in rows.values()]
        caller = code_search._Caller(
            conn, subject, q.scope(subject, source), q.DAY, None, lambda: datetime.now(UTC)
        )

        async def verified() -> int:
            size = code_search.PIECE
            pieces = [hits[one : one + size] for one in range(0, len(hits), size)]
            return sum([len((await caller.verified(piece)).hits) for piece in pieces])

        parts: dict[str, Callable[[], Awaitable[Any]]] = {
            "the selection": lambda: select(conn, source, "alice"),
            "rows of the candidates": lambda: manifest.rows(conn, named),
            "verification": verified,
        }
        for part, act in parts.items():
            records = [(await measured({"postgres": meter}, act))[0] for _ in range(10)]
            told = (f"{key} {statistics.median(one[key] for one in records):.3f}" for key in MEANS)
            print(f"\n== {part}, median of 10: {', '.join(told)}")
            seen, text = cProfile.Profile(time.process_time), io.StringIO()
            seen.enable()
            await act()
            seen.disable()
            pstats.Stats(seen, stream=text).sort_stats("tottime").print_stats(14)
            print("\n".join(line for line in text.getvalue().splitlines()[2:] if line.strip()))


async def memory(directory: Path, variant: str, who: str) -> None:
    """The highest resident size during one selection, over that before it. A selection over nothing
    comes first, so that what the first statement loads is not counted."""
    made = json.loads((directory / "corpus.json").read_text())

    def resident(name: str) -> int:
        lines = Path("/proc/self/status").read_text().splitlines()
        return next(int(line.split()[1]) for line in lines if line.startswith(name))

    async with Connections(made["database"])() as conn:
        with built(variant) as form:
            await select(form(conn), UUID(int=0), who)
            idle = resident("VmRSS")
            Path("/proc/self/clear_refs").write_text("5")  # the peak begins anew
            found = await select(form(conn), UUID(made["sources"]["3000"]), who)
    print(f"{variant} {who} {len(found)} snapshots: {(resident('VmHWM') - idle) / 1024:.1f} MiB")


def table(out: Path) -> None:
    """By cell and variant: median and p95 (nearest rank) of the seconds, median CPU, the load, the
    runs cut off, and the rounds in which both variants found the same."""

    def middle(values: Sequence[float]) -> str:
        return f"{statistics.median(values):.3f}"

    cells: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for line in out.read_text().splitlines():
        one = json.loads(line)
        cells[one["size"], one["operation"], one["word"], one["variant"]].append(one)
    for key, runs in sorted(cells.items()):
        walls = sorted(run["wall"] for run in runs)
        used = [name for name in ("python", "postgres", "zoekt") if name in runs[0]]
        cpu = ", ".join(f"{name} {middle([run[name] for run in runs])}" for name in used)
        loads = [run["load"] for run in runs]
        print(
            f"{' '.join(key)} (n={len(runs)}): {middle(walls)}/"
            f"{walls[math.ceil(0.95 * len(walls)) - 1]:.3f}; {cpu}; "
            f"load {min(loads):.0f}-{max(loads):.0f}; found {sorted({r['files'] for r in runs})}; "
            f"cut {sum(run['cut'] for run in runs)}; same {sum(r['same'] for r in runs)}"
        )
        if "parts" in runs[0]:
            names = dict.fromkeys(name for run in runs for name in run["parts"])
            parts = (f"{n} {middle([r['parts'].get(n, 0.0) for r in runs])}" for n in names)
            other = middle([run["wall"] - sum(run["parts"].values()) for run in runs])
            print(f"    {', '.join(parts)}, the rest {other}")


if __name__ == "__main__":
    kinds = {"selection": selections, "search": searches, "combined": combined}
    if sys.argv[1] in kinds:
        out, directory, seconds, *others = sys.argv[2:]
        asyncio.run(kinds[sys.argv[1]](Path(out), Path(directory), float(seconds), *others))
    elif sys.argv[1] == "profile":
        asyncio.run(profile(Path(sys.argv[2]), sys.argv[3]))
    elif sys.argv[1] == "documents":
        asyncio.run(documents(Path(sys.argv[2]), *sys.argv[3:]))
    elif sys.argv[1] == "memory":
        asyncio.run(memory(Path(sys.argv[2]), *sys.argv[3:]))
    elif sys.argv[1] == "table":
        table(Path(sys.argv[2]))
    elif sys.argv[1] == "count":
        for margin in (2, 3):
            case = dearest(margin)
            print(margin, case, names_that_come(*case, margin))
    elif sys.argv[1] == "shares":
        out, part, directory, seconds, *named = sys.argv[2:]
        servers = dict(one.split("=", 1) for one in named)
        asyncio.run(shares(Path(out), part, Path(directory), float(seconds), servers))
    else:
        servers = dict(one.split("=", 1) for one in sys.argv[3:])
        asyncio.run(run(Path(sys.argv[1]), float(sys.argv[2]), servers))
