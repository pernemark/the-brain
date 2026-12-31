"""M06-20: an issue key leads to its issue in Jira, self-hosted or Cloud, against real PostgreSQL.
Synthetic content only."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.connectors.jiracloud import items_policy
from brain.core.catalog import sources
from brain.relationships import traversal
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.relationships.link_world import MARKDOWN, LinkWorld
from tests.relationships.support import (
    ALICE,
    FRESHNESS,
    READERS,
    delete_asset,
    grant,
    scope_for,
    serialise,
)

TYPES = ("jira", "jiracloud")
KEY = "issue:ABC-7"
# What one link run of the note sent before M06-20, with a self-hosted source.
STATEMENTS = 17

pytestmark = pytest.mark.anyio


@pytest.fixture
def world() -> Iterator[LinkWorld]:
    with temporary_database(services.database_url()) as url:
        yield LinkWorld(url)


async def tracker(world: LinkWorld, connector_type: str) -> UUID:
    source = await world.connector(connector_type)
    await world.collection(source, "ABC")
    return source


async def issue(world: LinkWorld, source: UUID) -> UUID:
    asset, _ = await world.page(source, items_policy.issue_path("ABC", "ABC-7"), "i\n")
    return asset


async def note(world: LinkWorld) -> tuple[UUID, UUID]:
    repo = await world.connector()
    page, _ = await world.page(repo, "org/repo/a.md", "see ABC-7\n", media_type=MARKDOWN)
    return repo, page


async def test_a_source_added_before_the_page_was_read(world: LinkWorld) -> None:
    cloud = await tracker(world, "jiracloud")
    repo, page = await note(world)
    await world.sync(repo)
    assert await world.target(page, KEY) is None
    # The issue arrives later: only the run of its own source finds the page's key.
    found = await issue(world, cloud)
    await world.sync(cloud)
    assert await world.target(page, KEY) == found


async def test_a_source_added_after_the_page_was_read(world: LinkWorld) -> None:
    repo, page = await note(world)
    await world.sync(repo)
    assert await world.keys(page) == set()
    cloud = await tracker(world, "jiracloud")
    found = await issue(world, cloud)
    await world.sync(cloud, repo)
    assert await world.target(page, KEY) == found


@pytest.mark.parametrize("gone", TYPES)
@pytest.mark.parametrize("how", ["disabled", "deleted"])
async def test_the_same_key_in_both_types(world: LinkWorld, gone: str, how: str) -> None:
    made = {kind: await tracker(world, kind) for kind in TYPES}
    issues = {kind: await issue(world, source) for kind, source in made.items()}
    repo, page = await note(world)
    await world.sync(repo, *made.values())
    assert await world.target(page, KEY) is None

    (kept,) = [kind for kind in TYPES if kind != gone]
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        if how == "disabled":
            assert await sources.disable(conn, made[gone])
        else:
            await delete_asset(conn, issues[gone])
    # A disabled source runs no more; the run of the other one resolves.
    await world.link(made[kept])
    assert await world.target(page, KEY) == issues[kept]


@pytest.mark.parametrize("sees_issue", [True, False])
async def test_a_cloud_issue_that_may_not_be_seen(world: LinkWorld, sees_issue: bool) -> None:
    cloud = await tracker(world, "jiracloud")
    found = await issue(world, cloud)
    repo, page = await note(world)
    await world.sync(cloud, repo)
    assert await world.target(page, KEY) == found
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        await grant(conn, page, READERS)
        if sees_issue:
            await grant(conn, found, READERS)
        result = await traversal.related(
            conn,
            ALICE,
            scope_for(ALICE, repo, cloud),
            page,
            predicates=None,
            depth=1,
            limit=10,
            freshness=FRESHNESS,
        )
    ((edge),) = result.edges
    assert edge.object_key == KEY
    assert edge.object_asset_id == (found if sees_issue else None)
    assert (str(found) in serialise(result)) is sees_issue


@pytest.mark.parametrize("kind", TYPES)
async def test_a_link_run_sends_the_same_statements(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    source = await tracker(world, kind)
    await issue(world, source)
    repo, _ = await note(world)
    await world.sync(source)
    await world.extract(repo)

    sent: list[Any] = []
    execute = psycopg.AsyncCursor.execute

    async def counting(cursor: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        sent.append(query)
        return await execute(cursor, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.AsyncCursor, "execute", counting)
    await world.link(repo)
    assert len(sent) == STATEMENTS
