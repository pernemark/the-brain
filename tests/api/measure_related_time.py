"""The measurement of ``docs/work/M10-21.md`` criterion 1. Not a test: CI does not collect it.

    BRAIN_TEST_DATABASE_URL=... uv run python -m tests.api.measure_related_time [--quick]

It makes a database of its own, serves the real API and MCP apps on loopback in a second process
and asks them over HTTP. Only the search engines are answered by a stand-in. Every case has as
many control pairs (0 against 0) as test pairs, in alternating order. It prints figures and judges
nothing. Run it with nothing beside it. ``--quick`` only shows that the script works. Synthetic
data only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import uvicorn
from psycopg_pool import AsyncConnectionPool

from brain.api import related_route
from brain.api.app import create_app
from brain.api.search_engines import SearchEngines
from brain.api.walk_turns import STEP
from brain.core.identity import Caller
from brain.core.principals import Subject, parse_principal
from brain.mcp.server import create_mcp_app
from brain.permissions.evaluator import cache_from_settings, freshness_from_settings
from brain.permissions.scope_policy import EffectiveScope
from brain.relationships.traversal import related
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.postgres import temporary_database
from brain.testing.services import database_url
from tests.api.read_support import pool_settings
from tests.api.run_support import new_service
from tests.relationships.support import (
    AConn,
    BulkEdge,
    bulk_docs,
    bulk_edges,
    grant,
    new_enabled_source,
)
from tests.search import code_support
from tests.search.query_support import Node, candidate, found

READER = "fake:team/org-a/beta"
OTHERS = "fake:team/org-a/alpha"
ALIAS = "measured"
LEVELS = (0, 500, 2000, 3000, 4000, 5000, 7500, 10000)
DEPTHS = (1, 3)
HIDDEN_HITS = 180  # one request gives at most 200 candidates, and 20 of them are visible
VERSION = "2026-07-28"


# ---- the server process ------------------------------------------------------------------------


class Authenticator:
    """A token is ``<service identity>-<anything>``."""

    async def authenticate(self, credentials: str) -> Caller:
        name = credentials.split("-")[0]
        return Caller("service", name, datetime.now(UTC) + timedelta(hours=1))


@dataclass
class Watch:
    """The time of each walk in the route, and the longest stretch of the event loop in it."""

    walks: list[float]
    stretches: list[float]
    ticking: bool = False
    active: int = 0

    async def tick(self, done: asyncio.Event) -> float:
        longest, last = 0.0, time.perf_counter()
        while not done.is_set():
            await asyncio.sleep(0)
            now = time.perf_counter()
            longest, last = max(longest, now - last), now
        return longest

    def wrap(self) -> None:
        real = vars(related_route)["_answer"]

        async def timed(*args: Any) -> Any:
            done = asyncio.Event()
            ticker = asyncio.ensure_future(self.tick(done)) if self.ticking else None
            began = time.perf_counter()
            try:
                return await real(*args)
            finally:
                self.walks.append(time.perf_counter() - began)
                done.set()
                if ticker is not None:
                    self.stretches.append(await ticker)

        vars(related_route)["_answer"] = timed


def search_engines(settings: Any, plan: dict[str, Any]) -> SearchEngines:
    shown = [(UUID(a), UUID(r)) for a, r in plan["shown"]]
    hidden = [(UUID(a), UUID(r)) for a, r in plan["hidden_hits"]]
    plain, much = Node(ALIAS, space=None), Node(ALIAS, space=None)
    for node, hits in ((plain, shown), (much, hidden + shown)):
        node.revisions = dict(shown + hidden)
        node.keyword = found([candidate(asset, revision, 0) for asset, revision in hits])

    def answer(request: httpx.Request) -> httpx.Response:
        return (much if b"muchhidden" in request.content else plain)(request)

    def code(request: httpx.Request) -> httpx.Response:
        listing = request.url.path.endswith("/list")
        return httpx.Response(
            200, json=code_support.listing({}) if listing else code_support.answer()
        )

    return SearchEngines(
        OpenSearchClient(settings, httpx.MockTransport(answer)),
        ALIAS,
        None,
        ZoektClient(settings, httpx.MockTransport(code)),
    )


async def serve(plan_path: Path) -> None:
    plan = json.loads(plan_path.read_text())
    settings = pool_settings(
        plan["url"], plan_path.parent, database_pool_min=10, database_pool_max=10
    )
    watch = Watch([], [])
    watch.wrap()
    async with AsyncConnectionPool(
        plan["url"], min_size=10, max_size=10, kwargs={"autocommit": True}, open=False
    ) as pool:
        app = create_app(
            settings,
            {},
            authenticator=Authenticator(),
            connections=pool.connection,
            engines=search_engines(settings, plan),
            store=FakeContentStore(pool.connection),  # a refused revision reads nothing from it
        )

        async def measured(ticking: int = 0) -> dict[str, list[float]]:
            told = {"walks": list(watch.walks), "stretches": list(watch.stretches)}
            watch.walks.clear()
            watch.stretches.clear()
            watch.ticking = bool(ticking)
            return told

        app.add_api_route("/_measured", measured, methods=["GET"])
        servers = [
            uvicorn.Server(
                uvicorn.Config(one, host="127.0.0.1", port=port, log_level="error", ws="none")
            )
            for one, port in (
                (app, plan["port"]),
                (create_mcp_app(settings, app), plan["port"] + 1),
            )
        ]
        await asyncio.gather(*(server.serve() for server in servers))


# ---- the data ----------------------------------------------------------------------------------


async def prepare(
    url: str, levels: Sequence[int], own_lists: Sequence[tuple[int, int]] = ()
) -> dict[str, Any]:
    """A root for each of ``levels`` hidden assets that share one access list, and for each
    ``(hidden, principals)`` of ``own_lists`` a root whose hidden assets have a list of their own
    with that many principals."""
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        source = await new_enabled_source(conn)
        for name in ("svc1", "svc2"):
            await new_service(conn, name, [source], (READER,))

        async def docs(count: int, principal: str, marker: str, own: int = 0) -> list[Any]:
            made = await bulk_docs(conn, source, count, marker)
            async with conn.transaction():
                for doc in made:
                    mine = [f"github:team/own-{doc.asset_id.hex}-{k}" for k in range(own)]
                    await grant(conn, doc.asset_id, *(mine or [principal]))
            return made

        async def root(hidden: int, principal: str = READER, own: int = 0) -> str:
            top = (await docs(1, principal, "root"))[0]
            near = (await docs(1, READER, "near"))[0]
            edges = [BulkEdge(top.asset_id, "url:https://example.test/n", near.asset_id, [top])]
            if hidden:
                edges += [
                    BulkEdge(one.asset_id, f"url:https://example.test/h/{n}", top.asset_id, [one])
                    for n, one in enumerate(await docs(hidden, OTHERS, "hidden", own))
                ]
            await bulk_edges(conn, edges)
            return str(top.asset_id)

        roots = {str(level): await root(level) for level in levels}
        roots["0b"] = await root(0)
        for hidden_count, own in own_lists:
            roots[f"{hidden_count}x{own}"] = await root(hidden_count, own=own)
        roots["hidden-root"] = await root(500, OTHERS)
        roots["never"], roots["never-b"] = str(uuid4()), str(uuid4())
        shown = await docs(20, READER, "hit")
        hidden = await docs(HIDDEN_HITS, OTHERS, "nothit")
        older = await older_revision(conn, shown[0].asset_id)
        await conn.execute("UPDATE assets SET canonical_url = 'https://example.test/' || id")
        await conn.execute("ANALYZE")
    return {
        "source": str(source),
        "roots": roots,
        "shown": [(str(d.asset_id), str(d.revision_id)) for d in shown],
        "hidden_hits": [(str(d.asset_id), str(d.revision_id)) for d in hidden],
        "older": older,
    }


async def older_revision(conn: AConn, asset: UUID) -> dict[str, str]:
    """An earlier revision that failed, so that ``/read`` refuses it."""
    await conn.execute(
        "INSERT INTO asset_revisions "
        "(asset_id, source_revision, content_hash, crawl_status, reason) "
        "VALUES (%s, 'r0', NULL, 'failed', 'synthetic')",
        (asset,),
    )
    return {"asset": str(asset), "revision": "r0"}


# ---- the client --------------------------------------------------------------------------------


@dataclass
class Client:
    http: httpx.AsyncClient
    port: int
    roots: dict[str, str]
    requests: int = 0

    def headers(self, who: str) -> dict[str, str]:
        self.requests += 1
        return {"Authorization": f"Bearer {who}-{self.requests}"}

    async def get(self, path: str, who: str = "svc1") -> float:
        began = time.perf_counter()
        response = await self.http.get(
            f"http://127.0.0.1:{self.port}{path}", headers=self.headers(who)
        )
        taken = time.perf_counter() - began
        if response.status_code not in (200, 404):
            raise RuntimeError(f"{path.split('?')[0]}: {response.status_code}")
        return taken

    async def walk(self, root: str, depth: int, who: str = "svc1") -> float:
        return await self.get(f"/related/{self.roots[root]}?depth={depth}", who)

    async def tool(self, root: str, depth: int) -> float:
        headers = self.headers("svc1") | {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": VERSION,
            "Mcp-Method": "tools/call",
            "Mcp-Name": "related",
        }
        meta = {
            "io.modelcontextprotocol/protocolVersion": VERSION,
            "io.modelcontextprotocol/clientInfo": {"name": "measure", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "related",
                "arguments": {"asset": self.roots[root], "depth": depth},
                "_meta": meta,
            },
        }
        began = time.perf_counter()
        response = await self.http.post(
            f"http://127.0.0.1:{self.port + 1}/mcp", json=body, headers=headers
        )
        taken = time.perf_counter() - began
        if response.status_code != 200 or "result" not in response.text:
            raise RuntimeError(f"tools/call: {response.status_code} {response.text[:300]}")
        return taken

    async def measured(self, ticking: bool = False) -> dict[str, list[float]]:
        url = f"http://127.0.0.1:{self.port}/_measured?ticking={int(ticking)}"
        told: dict[str, list[float]] = (await self.http.get(url)).json()
        return told


# ---- pairs and figures -------------------------------------------------------------------------

Side = Callable[[str], Awaitable[float]]


async def pairs(count: int, side: Side, one: str, other: str) -> list[tuple[float, float]]:
    """``count`` pairs (``one``, ``other``), which of them goes first alternating."""
    taken = []
    for n in range(count):
        first, second = (one, other) if n % 2 == 0 else (other, one)
        got = {first: await side(first)}
        got[second] = await side(second)
        taken.append((got[one], got[other]))
    return taken


async def cases(
    count: int, side: Side, test: tuple[str, str], control: tuple[str, str]
) -> dict[str, list[tuple[float, float]]]:
    """Test pairs and control pairs, one of each in turn."""
    told: dict[str, list[tuple[float, float]]] = {"test": [], "control": []}
    for n in range(count):
        for name, (one, other) in (("test", test), ("control", control)):
            first, second = (one, other) if n % 2 == 0 else (other, one)
            got = {first: await side(first)}
            got[second] = await side(second)
            told[name].append((got[one], got[other]))
    return told


def ms(seconds: float) -> str:
    return f"{seconds * 1000:.1f}"


def step_of(seconds: float) -> int:
    return round(seconds / STEP)


def alone(told: dict[str, list[tuple[float, float]]]) -> str:
    """Criterion 1, one at a time: medians and how often the second of a pair was slower."""
    out = []
    for name, got in told.items():
        a, b = [p[0] for p in got], [p[1] for p in got]
        out.append(
            f"{name}: median {ms(statistics.median(a))} / {ms(statistics.median(b))} ms, "
            f"second slower {sum(y > x for x, y in got)}, first slower "
            f"{sum(x > y for x, y in got)} of {len(got)}"
        )
    return "; ".join(out)


def together(rows: list[dict[str, list[tuple[float, float]]]]) -> str:
    """Criterion 1, all one-at-a-time rows: how often each side of a pair was slower, summed."""
    out = []
    for name in ("test", "control"):
        got = [pair for row in rows for pair in row[name]]
        out.append(
            f"{name}: second slower {sum(y > x for x, y in got)}, first slower "
            f"{sum(x > y for x, y in got)} of {len(got)}"
        )
    return "; ".join(out)


def bursts(told: dict[str, list[tuple[float, float]]]) -> str:
    """By the step of the last answer: how often the second of a pair ended later or earlier."""
    out = []
    for name, got in told.items():
        later = sum(step_of(y) > step_of(x) for x, y in got)
        earlier = sum(step_of(y) < step_of(x) for x, y in got)
        steps = sorted({step_of(v) for p in got for v in p})
        out.append(
            f"{name}: different {later + earlier} (second later {later}, earlier {earlier}) "
            f"of {len(got)}, steps seen {steps}"
        )
    return "; ".join(out)


def spread(values: Sequence[float]) -> str:
    ordered = sorted(values)

    def at(share: float) -> float:
        return ordered[min(len(ordered) - 1, int(share * len(ordered)))]

    return f"n={len(ordered)} median {ms(at(0.5))}, p99 {ms(at(0.99))}, max {ms(ordered[-1])} ms"


def say(line: str) -> None:
    print(line, flush=True)


# ---- the cases ---------------------------------------------------------------------------------


async def direct(
    url: str, plan: dict[str, Any], counts: dict[str, int], tmp: Path, mapped: int = 1
) -> None:
    """Decision 2: the walk alone, called directly, and the longest stretch of the loop, for each
    root that ``counts`` names, so many times, for a caller with ``mapped`` mapped principals."""
    settings = pool_settings(url, tmp)
    others = [f"github:team/held-{n}" for n in range(mapped - 1)]
    principals = frozenset(parse_principal(one) for one in (READER, *others))
    caller = f"direct, caller with {mapped} mapped,"
    subject = Subject("service", "svc1", list(principals))
    # The run's principals are the subject's, its own one included, else nothing is read.
    scope = EffectiveScope(frozenset({UUID(plan["source"])}), subject.principals, narrowed=False)
    watch = Watch([], [])
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        for depth in DEPTHS:
            walks: dict[str, list[float]] = {name: [] for name in counts}
            stretches: dict[str, list[float]] = {name: [] for name in walks}
            for n in range(max(counts.values())):
                for name in list(walks)[:: 1 if n % 2 == 0 else -1]:
                    if n >= counts[name]:
                        continue
                    done = asyncio.Event()
                    ticker = asyncio.ensure_future(watch.tick(done))
                    await asyncio.sleep(0)
                    began = time.perf_counter()
                    found_one = await related(
                        conn,
                        subject,
                        scope,
                        UUID(plan["roots"][name]),
                        predicates=None,
                        depth=depth,
                        limit=50,
                        freshness=freshness_from_settings(settings),
                        cache=cache_from_settings(settings),
                    )
                    walks[name].append(time.perf_counter() - began)
                    done.set()
                    stretches[name].append(await ticker)
                    if not found_one.edges:  # a refused walk would measure nothing
                        raise RuntimeError("the direct walk showed no edge")
            for name in walks:
                over = sum(taken > STEP for taken in walks[name])
                say(f"{caller} depth {depth}, {name} hidden: {over} walks over one step")
                say(f"{caller} depth {depth}, {name} hidden: walk {spread(walks[name])}")
                say(
                    f"{caller} depth {depth}, {name} hidden: loop stretch {spread(stretches[name])}"
                )


async def measure(client: Client, sizes: argparse.Namespace) -> None:
    roots = client.roots
    for root in roots:
        await client.walk(root, 1)
    say("## in the route: the walk, its loop stretch (one at a time)")
    for depth in DEPTHS:
        for name in ("0", "500"):
            await client.measured(ticking=True)
            for _ in range(sizes.walks):
                await client.walk(name, depth)
            told = await client.measured()
            say(f"depth {depth}, {name} hidden: walk {spread(told['walks'])}")
            say(f"depth {depth}, {name} hidden: loop stretch {spread(told['stretches'])}")
    say("## the walk beside ten searches")
    stop = asyncio.Event()

    async def searching() -> None:
        while not stop.is_set():
            await client.get("/search?query=needle")

    beside = [asyncio.ensure_future(searching()) for _ in range(10)]
    for depth in DEPTHS:
        for name in ("0", "500"):
            await client.measured()
            for _ in range(sizes.walks):
                await client.walk(name, depth)
            told = await client.measured()
            say(f"depth {depth}, {name} hidden: walk {spread(told['walks'])}")
    stop.set()
    await asyncio.gather(*beside)

    rows = []
    for depth in DEPTHS:
        say(f"## one at a time, depth {depth}")
        for label, send in (("HTTP", client.walk), ("MCP", client.tool)):
            side = at_depth(send, depth)
            got = await cases(sizes.alone, side, ("0", "500"), ("0", "0b"))
            rows.append(got)
            say(f"{label}, 0 / 500 hidden: {alone(got)}")
            got = await cases(sizes.alone, side, ("never", "hidden-root"), ("never", "never-b"))
            rows.append(got)
            say(f"{label}, never / hidden root: {alone(got)}")

        say(f"## bursts of one identity, depth {depth} (step of the last answer)")
        for n in sizes.bursts:
            got = await cases(sizes.pairs, burst(client, n, depth), ("0", "500"), ("0", "0b"))
            say(f"{n} at once, 0 / 500 hidden: {bursts(got)}")
        got = await cases(
            sizes.pairs, burst(client, 10, depth), ("never", "hidden-root"), ("never", "never-b")
        )
        say(f"10 at once, never / hidden root: {bursts(got)}")
        say(f"## under load, depth {depth} (step of the last answer)")
        for kind, label in (("identities", "two identities"), ("searches", "with 10 searches")):
            got = await cases(
                sizes.loaded, burst(client, 10, depth, kind), ("0", "500"), ("0", "0b")
            )
            say(f"{label}, 0 / 500 hidden: {bursts(got)}")

        say(f"## many hidden, depth {depth}")
        for level in LEVELS[1:]:
            await client.measured()
            taken = [await client.walk(str(level), depth) for _ in range(sizes.alone)]
            told = await client.measured()
            later = sum(step_of(t) > 1 for t in taken)
            say(
                f"{level} hidden: {later} of {len(taken)} answers after the first step; "
                f"walk {spread(told['walks'])}"
            )

    say(f"## one at a time, the {len(rows)} rows together")
    say(together(rows))


def burst(client: Client, n: int, depth: int, kind: str = "one") -> Side:
    """``n`` requests of one identity at once, with what loads the service beside them; the time
    of the last of the ``n``."""

    async def side(root: str) -> float:
        extra: list[Awaitable[float]] = []
        if kind == "identities":
            extra = [client.walk(root, depth, "svc2") for _ in range(n)]
        elif kind == "searches":
            extra = [client.get("/search?query=needle") for _ in range(10)]
        own = [client.walk(root, depth) for _ in range(n)]
        got = await asyncio.gather(*own, *extra)
        return max(got[:n])

    return side


def at_depth(send: Callable[[str, int], Awaitable[float]], depth: int) -> Side:
    async def side(root: str) -> float:
        return await send(root, depth)

    return side


async def search_and_read(client: Client, plan: dict[str, Any], count: int) -> None:
    say("## search and read (for the pull request)")
    older = plan["older"]

    async def search(query: str) -> float:
        return await client.get(f"/search?query={query}")

    got = await cases(count, search, ("needle", "muchhidden"), ("needle", "needle2"))
    say(f"search, 0 / {HIDDEN_HITS} hidden hits: {alone(got)}")

    async def read(revision: str) -> float:
        return await client.get(f"/read/{older['asset']}?revision={revision}")

    got = await cases(count, read, ("never-was", older["revision"]), ("never-was", "never-was-b"))
    say(f"read, unknown / older refused revision: {alone(got)}")


def machine() -> str:
    return f"cores {os.cpu_count()}, load {os.getloadavg()}"


async def main(sizes: argparse.Namespace) -> None:
    with temporary_database(database_url()) as url:
        say(f"before: {machine()}, step {STEP} s, sizes {vars(sizes)}")
        began = time.monotonic()
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            counts = dict.fromkeys(("0", "500", "0b"), sizes.walks)
            if sizes.direct_only:  # criterion 1, lists of their own
                counts |= dict.fromkeys(("500x5", "500x100", "500x1000"), sizes.walks)
                counts |= dict.fromkeys(("7500", "7500x5"), sizes.alone)
                own = ((500, 5), (500, 100), (500, 1000), (7500, 5))
                plan = await prepare(url, (0, 500, 7500), own)
            else:
                plan = await prepare(url, LEVELS)
            plan |= {"url": url, "port": sizes.port}
            (tmp / "plan.json").write_text(json.dumps(plan))
            say("## walk alone, called directly (decision 2)")
            await direct(url, plan, counts, tmp)
            if sizes.direct_only:  # callers with many principals: 256 is MAX_SCOPE, and 500
                many = {name: n for name, n in counts.items() if not name.startswith("7500")}
                for mapped in (256, 500):
                    await direct(url, plan, many, tmp, mapped)
            if sizes.direct_only:
                say(f"after: {machine()}, took {time.monotonic() - began:.0f} s")
                return
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "tests.api.measure_related_time",
                    "--serve",
                    str(tmp / "plan.json"),
                ]
            )
            try:
                async with httpx.AsyncClient(
                    trust_env=False, timeout=60, limits=httpx.Limits(max_connections=200)
                ) as http:
                    client = Client(http, sizes.port, plan["roots"])
                    for _ in range(300):
                        try:
                            await client.measured()
                            break
                        except httpx.TransportError:
                            await asyncio.sleep(0.1)
                    await measure(client, sizes)
                    await search_and_read(client, plan, sizes.alone)
            finally:
                server.terminate()
                server.wait(30)
    say(f"after: {machine()}, took {time.monotonic() - began:.0f} s")


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--direct-only", action="store_true")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--serve", type=Path)
    given = parser.parse_args()
    if given.serve is None:
        full = not given.quick
        given.walks = 300 if full else 3
        given.alone = 30 if full else 2
        given.pairs = 24 if full else 1
        given.loaded = 48 if full else 1
        given.bursts = [6, 10, 20, 30] if full else [6]
    return given


if __name__ == "__main__":
    asked = arguments()
    if asked.serve is not None:
        asyncio.run(serve(asked.serve))
    else:
        del asked.serve
        asyncio.run(main(asked))
