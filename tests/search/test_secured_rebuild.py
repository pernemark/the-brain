"""The rebuild where the security plugin is on (M08-19 criteria 1 and 3). Synthetic data only.

The plugin holds an index of its own, so a request that names indexes by a pattern is refused there.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from brain.core import fetch_transport
from brain.search.search_credential import SEARCH_PASSWORD_SECRET
from brain.search.search_errors import IndexRejected
from tests.search import query_support as q
from tests.search import rebuild_support as support
from tests.search.support import World, lines
from tests.search.test_secured_opensearch import Secured, secured
from tests.worker.test_main import worker_env

__all__ = ["secured"]  # the fixture of the stand-in, used by name here
pytestmark = pytest.mark.anyio
Call = Callable[..., Awaitable[httpx.Response]]


async def _source(world: World) -> tuple[UUID, UUID]:
    """A source with one item granted to Alice whose documents need no content read."""
    source = await world.source()
    asset = await world.add(source, "a.md", title="zebra crossing", link=None)
    return source, asset


async def _targets(call: Call, alias: str) -> list[str]:
    answer = await call("GET", f"/_alias/{alias}")
    return [] if answer.status_code == 404 else sorted(answer.json())


async def _indexes(call: Call, alias: str) -> list[str]:
    answer = await call("GET", f"/_cat/indices/{alias}*?format=json")
    return sorted(row["index"] for row in answer.json())


async def _assert_found_by_alice_alone(world: World, call: Call, source: UUID, asset: UUID) -> None:
    refreshed = await call("POST", f"/{world.alias}/_refresh")
    assert refreshed.status_code == 200
    assert q.ids(await q.find(world, "zebra", source)) == [asset]
    assert q.ids(await q.find(world, "zebra", source, who=q.bob())) == []


def _command(world: World, secured: Secured, directory: Path) -> tuple[int, str]:
    """``rebuild_index rebuild`` in a subprocess against the secured node."""
    env = worker_env(
        world.connect.url,
        directory,
        BRAIN_SEARCH_URL=secured.url,
        BRAIN_SEARCH_USERNAME=secured.username,
        BRAIN_SEARCH_CA_FILE=str(secured.ca_file),
        BRAIN_SEARCH_INDEX=world.alias,
        BRAIN_SEARCH_INDEX_REPLICAS="0",
        BRAIN_LOG_LEVEL="INFO",
    )
    (directory / "secrets" / SEARCH_PASSWORD_SECRET).write_text(secured.password)
    done = subprocess.run(
        [sys.executable, "-m", "brain.worker.rebuild_index", "rebuild", "--grace-seconds", "0"],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert secured.password not in done.stdout + done.stderr
    return done.returncode, done.stdout


@pytest.mark.parametrize("how", ["function", "command"])
@pytest.mark.parametrize("start", ["first", "replacing"])
async def test_a_rebuild_moves_the_alias_on_a_secured_node(
    world: World, secured: Secured, start: str, how: str, tmp_path: Path
) -> None:
    source, asset = await _source(world)
    old: list[str] = []
    if start == "replacing":
        await world.run(source)
        old = await _targets(secured.call, world.alias)
        assert len(old) == 1
    else:
        assert await _targets(secured.call, world.alias) == []

    if how == "function":
        report = await support.rebuild(world)
        new = report.index
        assert report.replaced == tuple(old)
    else:
        code, out = await asyncio.to_thread(_command, world, secured, tmp_path)
        assert code == 0, out
        new = out.strip().splitlines()[-1].split()[1]

    assert new not in old
    assert await _targets(secured.call, world.alias) == [new]
    assert await _indexes(secured.call, world.alias) == [new]
    await _assert_found_by_alice_alone(world, secured.call, source, asset)


@pytest.fixture(params=["plain", "secured"])
def node(request: pytest.FixtureRequest, world: World) -> Call:
    """The requests of the node ``world`` is set to, plain or secured."""
    if request.param == "plain":
        return world.call
    found: Secured = request.getfixturevalue("secured")
    return found.call


async def test_a_refused_switch_keeps_the_old_index(world: World, node: Call) -> None:
    source, asset = await _source(world)
    await world.add(source, "b.md", lines("beta words"), link=None)
    await world.run(source)
    (old,) = await _targets(node, world.alias)
    # The node itself refuses to change the aliases of a read-only index; it still serves it.
    block = f"/{old}/_settings"
    blocked = await node("PUT", block, {"index.blocks.read_only": True})
    assert blocked.status_code == 200, blocked.text
    transport = support.Hooked(_nothing)
    context = fetch_transport.tls_context(world.settings.search_ca_file)
    transport.inner = httpx.AsyncHTTPTransport(verify=context)  # it trusts the run's own CA
    try:
        with pytest.raises(IndexRejected):
            await support.rebuild(world, None, transport)
        assert "POST /_aliases" in transport.requests
        assert await _targets(node, world.alias) == [old]
        assert await _indexes(node, world.alias) == [old]
        await _assert_found_by_alice_alone(world, node, source, asset)
    finally:
        await node("PUT", block, {"index.blocks.read_only": None})


async def _nothing(request: httpx.Request) -> None:
    del request
