"""Measure what the ``branch:`` atoms of the snapshots cost in Zoekt (M08-25). Synthetic data only.

    PYTHONPATH=. uv run python scripts/dev/snapshot_atoms_measure.py DIR SECONDS SIZE=CONTAINER...

``DIR`` is the directory that ``snapshot_atoms_corpus.py`` filled. Each ``CONTAINER`` is a running
pinned Zoekt web server over ``DIR/index-SIZE``, with port 6070 published on 127.0.0.1. Rounds are
added to ``DIR/results.jsonl`` until there are :data:`ROUNDS` or ``SECONDS`` are over, after one
round that is not kept. Each round runs every size, word, operation and query text once, in mixed
order, and then asks both texts for every matching file and compares the answers.

The text without the atoms is ``names_query`` without its inner brackets, in this process only.
Zoekt's CPU is that of its container's cgroup, read when it has come to rest before and after.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from tests.search import query_support as q
from tests.search.code_corpus import BROAD, WORD
from tests.search.support import Connections

from brain.config import Settings
from brain.search import code_manifest as manifest
from brain.search import code_search
from brain.search import zoekt_query_policy as query
from brain.search.search_errors import CodeIndexUnavailable
from brain.search.zoekt_client import NAMES_GROUP, ZoektClient

ROUNDS = 20
WORDS = {"rare": WORD, "broad": BROAD}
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


class Zoekt:
    """One web server: its address and the CPU its cgroup has used."""

    def __init__(self, container: str) -> None:
        def docker(*words: str) -> str:
            return subprocess.check_output(["docker", *words], text=True).strip()

        found = docker("inspect", "-f", "{{.Id}}", container)
        self.url = "http://" + docker("port", container, "6070").splitlines()[0]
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

    async def search(self, word: str) -> list[str]:
        subject = q.alice()
        async with self.connect() as conn:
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


async def run(directory: Path, seconds: float, servers: dict[str, str]) -> None:
    end = time.monotonic() + seconds
    made = json.loads((directory / "corpus.json").read_text())
    corpora: dict[str, Corpus] = {}
    for size, container in servers.items():
        source = UUID(made["sources"][size])
        corpora[size] = Corpus(made["database"], source, Zoekt(container))
        await corpora[size].load(int(size))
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


if __name__ == "__main__":
    asyncio.run(
        run(
            Path(sys.argv[1]),
            float(sys.argv[2]),
            dict(one.split("=", 1) for one in sys.argv[3:]),
        )
    )
