"""GitHub passes the connector contract kit with the registered factory (M05-6 criteria 2
and 4). Synthetic organisation (``org_fake``), real mirror store over its local transport."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import connector as github
from brain.core.connector_api import (
    MAX_TITLE_BYTES,
    Connector,
    ItemDenied,
    ItemRef,
    Registry,
    Source,
)
from brain.testing.connector_contract import run_contract
from tests.connectors.github.app_support import KeyReads, captured_logs, sync_app_config
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import (
    APP_PLANS,
    LONG_ID,
    PLANS,
    World,
    scenario,
    source,
    token_settings,
)
from tests.connectors.github.org_fake import ALPHA, ETA, GitHubModel, OrgTransport
from tests.connectors.github.org_git import build
from tests.connectors.github.rest_support import Reads
from tests.connectors.github.sync_support import with_known

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]


@pytest.fixture
async def world(tmp_path: Path) -> World:
    model = GitHubModel()
    return World(model, await build(model, tmp_path))


def _mirrors(tmp_path: Path) -> Path:
    root = tmp_path / "mirrors"
    root.mkdir()
    return root


async def test_kit_token_mode(world: World, tmp_path: Path) -> None:
    transport = OrgTransport(world.model)
    built = source(transport, world.remotes, _mirrors(tmp_path), token_settings(), Reads().reader())
    report = await run_contract(github.factory, scenario(world, built, transport=transport))
    assert report.steps == len(PLANS)
    assert report.rate_limited == 4
    assert report.left_deleted >= 1
    assert report.too_large >= 1
    assert report.permission_unknown >= 1
    assert {"added", "deleted"} <= report.kinds
    assert report.fetched > 0
    assert report.evidence > 0
    await _checks_after(built)


async def _checks_after(built: Source) -> None:
    """What the kit does not say: skipped long path, rule 18 titles, pages were followed."""
    registry = Registry()
    registry.register("github", github.factory)
    connector = registry.get("github")()
    found = (await connector.discover(built)).discovery
    listed = {item.ref.external_id: item for item in found.items}
    assert listed[LONG_ID].status == "skipped"
    assert listed["repo/1005/tree"].reason == "disabled"
    forms = {external_id.split("/")[2] for external_id in listed if external_id.count("/") > 1}
    assert {"file", "commit", "issue", "pull"} <= forms
    titles = {}
    for number in (3, 4, 5):
        ref = ItemRef(f"repo/{ALPHA}/issue/{number}")
        titles[number] = (await connector.fetch(built, ref)).title
    head = "synthetic-org/alpha#"
    assert titles[3] == f"{head}3: nultitle"
    assert titles[4] == f"{head}4: lone \ufffd surrogate"
    assert len((titles[5] or "").encode()) == MAX_TITLE_BYTES


async def test_denied_repository_is_denied(world: World, tmp_path: Path) -> None:
    """The denied step's claim that the kit only tolerates: both calls raise ``ItemDenied``."""
    transport = OrgTransport(world.model)
    built = source(transport, world.remotes, _mirrors(tmp_path), token_settings(), Reads().reader())
    connector = github.factory()
    await connector.changes(with_known(built), None)  # fills the mirrors
    head = world.remotes.heads[ETA]
    names = (f"repo/{ETA}", f"repo/{ETA}/file/README.md", f"repo/{ETA}/commit/{head}")
    refs = [await _ref(connector, built, name) for name in names]
    world.model.record_403.add(ETA)
    world.model.repos[ETA].disabled = True
    for ref in refs:
        with pytest.raises(ItemDenied):
            await connector.fetch(built, ref)
        with pytest.raises(ItemDenied):
            await connector.permissions(built, ref)


async def _ref(connector: Connector, built: Source, name: str) -> ItemRef:
    found = await connector.discover(built)
    return next(item.ref for item in found.items if item.ref.external_id == name)


class _Watched:
    """A connector of the factory, noting that it was used and every value and error it gave."""

    def __init__(self, seen: list[str], used: set[int]) -> None:
        self._inner: Connector = github.factory()
        self._seen = seen
        self._used = used
        self.connector_type = self._inner.connector_type
        self.principal_namespaces = self._inner.principal_namespaces

    def __getattr__(self, name: str) -> Any:
        call = getattr(self._inner, name)

        async def watched(*args: Any) -> Any:
            self._used.add(id(self))
            try:
                value = await call(*args)
            except Exception as error:
                self._seen.append(f"{error!r} {error}")
                raise
            self._seen.append(repr(value))
            return value

        return watched


async def test_kit_app_mode(world: World, tmp_path: Path) -> None:
    transport = OrgTransport(world.model)
    settings = sync_app_config(token_settings())
    built = source(transport, world.remotes, _mirrors(tmp_path), settings, KeyReads().reader())
    seen: list[str] = []
    used: set[int] = set()
    made: list[_Watched] = []  # kept, so that no two have one ``id``

    def make() -> Connector:
        made.append(_Watched(seen, used))
        return made[-1]

    with captured_logs() as logs:
        report = await run_contract(make, scenario(world, built, APP_PLANS, transport=transport))
    assert report.rate_limited == 4
    assert report.left_deleted >= 1
    assert report.too_large >= 1
    assert report.fetched > 0
    posts = [hop for hop in transport.sent if hop.method == "POST"]
    # one per instance, and one for each of the four calls that the limit refused
    assert len(posts) - report.rate_limited == len(world.model.minted) == len(used)
    assert len(transport.sent) > 5 * len(posts)  # not one per call
    text = " ".join(seen) + logs.getvalue()
    assert not [token for token in world.model.minted if token in text]
