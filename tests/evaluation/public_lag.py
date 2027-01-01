"""Ingestion lag over the replayed public corpus (M11-4 decision 5): in each of the five sources one
item is changed, one reader loses the right to another and a third is deleted, and the runs that see
it are started.

The definition is M12-2's: from the start of the run (``sync_runs.started_at``) to the end of its
``index`` job for the change; to the moment ``GET /read`` answers 404, asked by the caller
concerned, for the right and for the deletion. A value that a fake cannot make is ``None`` with its
reason, never an estimate. A web source has no readers of its own: its right is taken from
everybody, by a page that is still linked and begins to answer 401 (M11-7). Replay times: no waiting
between runs, no network, no rate limit.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import httpx
import psycopg

from brain.core.pipeline_trigger import trigger_key
from brain.testing.fake_git import add_commits
from tests.connectors.github.org_fake import ALPHA, BETA
from tests.connectors.jira import model as jira_model
from tests.connectors.web.crawl_support import status
from tests.evaluation import public_fakes, synthetic_world
from tests.evaluation.public_world import World

MARKER = "scorecard lag marker"
POLL_SECONDS = 0.05
CONNECTORS = ("web", "files", "github", "confluence", "jira")
# The pages of the web source that the run takes the right to, deletes and leaves alone.
WEB_CLOSED = f"{public_fakes.WEB}/da/art-15"
WEB_DELETED = f"{public_fakes.WEB}/da/art-13"
WEB_UNTOUCHED = f"{public_fakes.WEB}/da/art-16"


@dataclass(frozen=True)
class Item:
    asset: UUID
    caller: str


@dataclass(frozen=True)
class Values:
    connector_type: str
    changes_millis: int | None
    revocations_millis: int | None
    deletions_millis: int | None


async def _asset(world: World, kind: str, external_id: str) -> UUID:
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        found = await (
            await conn.execute(
                "SELECT id FROM assets WHERE source_id = %s AND external_id = %s",
                (world.ids[kind], external_id),
            )
        ).fetchone()
    assert found is not None, (kind, external_id)
    asset: UUID = found[0]
    return asset


async def _read(http: httpx.AsyncClient, world: World, item: Item) -> httpx.Response:
    headers = {"Authorization": f"Bearer {world.tokens[item.caller]}"}
    response = await http.get(f"/read/{item.asset}", headers=headers)
    assert response.status_code in (200, 404), response.status_code
    return response


def _revision(response: httpx.Response) -> str:
    assert response.status_code == 200
    revision: str = response.json()["results"][0]["citation"]["revision"]
    return revision


def _millis(start: datetime, end: datetime) -> int:
    return round((end - start).total_seconds() * 1000)


async def _run_start(world: World, kind: str, job: str, since: datetime) -> tuple[UUID, datetime]:
    """The one run of ``kind``'s source that started at or after ``since``."""
    wanted = ("reconcile",) if job == "reconcile" else ("backfill", "incremental")
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        rows = await (
            await conn.execute(
                "SELECT id, started_at FROM sync_runs WHERE source_id = %s"
                " AND kind = ANY(%s) AND started_at >= %s",
                (world.ids[kind], list(wanted), since),
            )
        ).fetchall()
    assert len(rows) == 1, (kind, job, len(rows))
    return rows[0][0], rows[0][1]


async def _indexed_at(world: World, run: UUID) -> datetime:
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        found = await (
            await conn.execute(
                "SELECT updated_at FROM jobs WHERE idempotency_key = %s AND state = 'succeeded'",
                (trigger_key("index", run),),
            )
        ).fetchone()
    assert found is not None, run
    end: datetime = found[0]
    return end


async def _change(world: World, kind: str) -> str:
    """Change one item of ``kind``; gives its external id."""
    web = world.web
    if kind == "web":
        url = f"{public_fakes.WEB}/da/art-12"
        page = web.pages[url]
        body = page.body.replace(b"</body>", f"<p>{MARKER}</p></body>".encode())
        assert body != page.body
        web.pages[url] = type(page)(page.status, page.headers, body)
        return url
    if kind == "files":
        path, other = sorted(world.share.iterdir())[0], sorted(world.share.iterdir())[3]
        path.write_bytes(other.read_bytes())  # in place: the same file, with another page's text
        return f"fid:{path.stat().st_ino}"
    if kind == "github":
        await add_commits(world.git.remotes.paths[ALPHA], [{b"README.md": MARKER.encode()}])
        world.git.model.touch()
        return f"repo/{ALPHA}/file/README.md"
    if kind == "confluence":
        world.wiki.stamp = synthetic_world.now
        ident = _pages(world)[0]
        world.wiki.bodies[ident] += f"<p>{MARKER}</p>"
        world.wiki.edit(ident)
        return ident
    world.tracker.stamp = synthetic_world.now
    ident = _tickets(world)[0]
    world.tracker.issues[ident].description += f" {MARKER}"
    world.tracker.edit(ident, comments=False)
    return ident


def _pages(world: World) -> list[str]:
    """Pages that everybody may see and that hold no other page."""
    nodes = world.wiki.nodes
    holders = {node.holder for node in nodes.values()}
    closed = set(public_fakes.access()["restricted_pages"])
    found = []
    for ident, node in sorted(nodes.items()):
        above = {ident}
        held = node.holder
        while held is not None:
            above.add(held)
            held = nodes[held].holder
        if ident not in holders and not above & closed:
            found.append(ident)
    return found


def _tickets(world: World) -> list[str]:
    issues = world.tracker.issues
    return sorted(ident for ident, one in issues.items() if one.level is None)


async def _take_and_delete(world: World, kind: str) -> tuple[tuple[str, str], str]:
    """Take one reader's right and delete another item of ``kind``; gives the external id and reader
    of the first and the id of the second."""
    web = world.web
    if kind == "web":
        web.pages[WEB_CLOSED] = status(401)  # still linked: its answer is what takes it away
        web.pages[WEB_DELETED] = status(404)
        index = web.pages[f"{public_fakes.WEB}/"]
        body = index.body.replace(b'href="/da/art-13"', b'href="/da/art-14"')
        assert body != index.body
        web.pages[f"{public_fakes.WEB}/"] = type(index)(index.status, index.headers, body)
        return (WEB_CLOSED, "intern"), WEB_DELETED
    if kind == "files":
        _, closed, removed = sorted(world.share.iterdir())[:3]
        ids = [f"fid:{path.stat().st_ino}" for path in (closed, removed)]
        closed.chmod(0o000)  # nobody may read it now; the share's one reader was the owner
        removed.unlink()
        return (ids[0], "planner"), ids[1]
    if kind == "github":
        repo = world.git.model.repos[BETA]
        repo.visibility, repo.collaborators, repo.teams = "private", [7], []
        world.git.model.touch()
        await add_commits(world.git.remotes.paths[ALPHA], [{world.git.removed.encode(): None}])
        return (f"repo/{BETA}/file/README.md", "intern"), f"repo/{ALPHA}/file/{world.git.removed}"
    if kind == "confluence":
        _, taken, gone = _pages(world)[:3]
        world.wiki.restrict(taken, groups=["leads"])
        world.wiki.trash(gone)
        return (taken, "intern"), gone
    _, taken, gone = _tickets(world)[:3]
    world.tracker.secure(taken, jira_model.LEVEL)
    world.tracker.delete(gone)
    return (taken, "intern"), gone


async def _gone_at(http: httpx.AsyncClient, world: World, items: list[Item]) -> list[datetime]:
    """When ``read`` first answered 404 for each of ``items``."""
    seen: dict[Item, datetime] = {}
    while len(seen) < len(items):
        for item in items:
            if item not in seen and (await _read(http, world, item)).status_code == 404:
                seen[item] = datetime.now(UTC)
        await asyncio.sleep(POLL_SECONDS)
    return [seen[item] for item in items]


def values(
    kind: str, changes_millis: int, started: datetime, moments: Sequence[datetime]
) -> Values:
    """The values of ``kind``: ``moments`` are the first 404 of the deleted item and of the one
    whose right was taken, in this order."""
    deleted, revoked = (_millis(started, moment) for moment in moments)
    return Values(kind, changes_millis, revoked, deleted)


async def _measure(world: World, http: httpx.AsyncClient, kind: str) -> Values:
    changed_at = datetime.now(UTC)
    reader = "planner"
    external = await _change(world, kind)
    changed = Item(await _asset(world, kind, external), reader)
    before = _revision(await _read(http, world, changed))  # nothing has run since the change
    await world.sync(kind)
    run, started = await _run_start(world, kind, "sync", changed_at)
    changes = _millis(started, await _indexed_at(world, run))
    assert _revision(await _read(http, world, changed)) != before, kind  # the run saw the change
    assert 0 <= changes <= _millis(changed_at, datetime.now(UTC)), (kind, changes)

    taken_at = datetime.now(UTC)
    revoked, deleted = await _take_and_delete(world, kind)
    items = [
        Item(await _asset(world, kind, deleted), "planner" if kind == "files" else "intern"),
        Item(await _asset(world, kind, revoked[0]), revoked[1]),
    ]
    for item in items:  # readable until the run sees it
        assert (await _read(http, world, item)).status_code == 200, (kind, item.caller)
    if kind == "web":
        untouched = Item(await _asset(world, kind, WEB_UNTOUCHED), revoked[1])
        assert (await _read(http, world, untouched)).status_code == 200
        index = world.web.pages[f"{public_fakes.WEB}/"].body
        assert f'href="{WEB_CLOSED.removeprefix(public_fakes.WEB)}"'.encode() in index
        asked = len(world.web.sent)

    running = asyncio.create_task(world.sync(kind, job="reconcile"))
    gone = asyncio.create_task(_gone_at(http, world, items))
    done, _ = await asyncio.wait({running, gone}, timeout=200, return_when=asyncio.FIRST_COMPLETED)
    await running
    assert done
    async with asyncio.timeout(10):  # the run has ended: what is not 404 now will not be
        moments = await gone
    if kind == "web":  # the run asked for the closed page and was told to sign in
        sent, answered = world.web.sent[asked:], world.web.responses[asked:]
        answers = {(one.url, two.status) for one, two in zip(sent, answered, strict=True)}
        assert (WEB_CLOSED, 401) in answers
        assert (await _read(http, world, untouched)).status_code == 200
    _, started = await _run_start(world, kind, "reconcile", taken_at)
    found = values(kind, changes, started, moments)
    for value in (found.revocations_millis, found.deletions_millis):
        assert value is not None, found
        assert 0 <= value <= _millis(taken_at, datetime.now(UTC)), found
    return found


async def measure(world: World) -> list[Values]:
    async with httpx.AsyncClient(base_url=world.address, timeout=60) as http:
        return [await _measure(world, http, kind) for kind in CONNECTORS]
