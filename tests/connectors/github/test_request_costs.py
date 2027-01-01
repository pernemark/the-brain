"""M05-20 criterion 7: the REST requests of each call, of an idle pass and of a reconcile, so that a
change of the cost is seen in review (the table of ``docs/work/M05-20.md`` decision 5). Listings
fit one page. Synthetic organisations (``org_fake``)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import GitHubConnector
from brain.connectors.github import git_path_policy as paths
from brain.core import group_size_calc
from brain.core.connector_api import ItemRef, RateLimited
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.app_support import KeyReads, sync_app_config
from tests.connectors.github.budget_support import ItemReads
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import source, token_settings
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import (
    ALPHA,
    BETA,
    EPSILON,
    FETCHING,
    GitHubModel,
    OrgTransport,
    Thread,
)
from tests.connectors.github.org_git import build
from tests.connectors.github.rest_support import Reads

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

FETCH = {"repo": 1, "file": 1, "commit": 1, "issue": 3, "pull": 3}
PERMISSIONS = {
    "public": {"repo": 1, "file": 1, "commit": 1, "issue": 2, "pull": 2},
    "private": {"repo": 3, "file": 3, "commit": 3, "issue": 4, "pull": 4},
    # team 10 has a team below it: the tree and the teams are read twice (M05-24 decision 7)
    "private with teams": {"repo": 7, "file": 7, "commit": 7, "issue": 8, "pull": 8},
}
# after another item of the repository, within a minute (M05-22 decision 7); ``repo`` as above
SHARED = {"file": 0, "commit": 0, "issue": 1, "pull": 1}


def split(transport: OrgTransport, since: int) -> tuple[int, int]:
    """(REST requests, installation token requests) since the ``since``-th."""
    sent = transport.sent[since:]
    posts = len([hop for hop in sent if hop.method == "POST"])
    return len(sent) - posts, posts


@pytest.mark.parametrize("app", [False, True])
@pytest.mark.parametrize("access", list(PERMISSIONS))
async def test_the_cost_of_an_item(tmp_path: Path, access: str, app: bool) -> None:
    model = GitHubModel()
    repo = model.repos[ALPHA]
    model.repos = {ALPHA: repo}
    remotes = await build(model, tmp_path)
    repo.visibility = access.split()[0]
    repo.teams = [10] if access == "private with teams" else []
    transport = OrgTransport(model)
    transport.page = 100
    root = tmp_path / "mirrors"
    root.mkdir()
    settings: Any = sync_app_config(token_settings()) if app else token_settings()
    reads = KeyReads().reader() if app else Reads().reader()
    built = source(transport, remotes, root, settings, reads)
    connector = GitHubConnector()
    listed = {i.ref.external_id: i.ref for i in (await connector.discover(built)).items}
    assert split(transport, 0)[1] == (1 if app else 0)
    refs: dict[str, ItemRef] = {
        "repo": listed[f"repo/{ALPHA}"],
        "file": listed[paths.file_id(ALPHA, b"README.md")],
        "commit": listed[paths.commit_id(ALPHA, remotes.heads[ALPHA])],
        "issue": listed[f"repo/{ALPHA}/issue/1"],
        "pull": listed[f"repo/{ALPHA}/pull/2"],
    }
    fetched, evidence, shared = {}, {}, {}
    for form, ref in refs.items():
        before = len(transport.sent)
        await connector.fetch(built, ref)
        fetched[form], posts = split(transport, before)
        before = len(transport.sent)
        await connector.permissions(built, ref)
        evidence[form], more = split(transport, before)
        assert posts == more == 0
    assert fetched == FETCH
    assert evidence == PERMISSIONS[access]
    for form in ("repo", "commit", *SHARED):  # the second one reads for those after it
        before = len(transport.sent)
        await connector.permissions(built, refs[form])
        shared[form], _ = split(transport, before)
    assert shared == {"repo": PERMISSIONS[access]["repo"], **SHARED}


@pytest.fixture(params=[False, True], ids=["token", "app"])
def app(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: bool
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, app=app) as made:
        made.remotes.push(ALPHA, made.remotes.alpha["first"])
        made.transport.page = 100
        yield made


async def test_the_cost_of_an_idle_pass_and_a_reconcile(rig: OrgRig, app: bool) -> None:
    """Seven repositories in two organisations, one of them disabled."""
    await rig.sync()
    token = 1 if app else 0  # one per job
    inventory = 2 * 2  # an organisation object and a page of repositories each
    listings = 6 * 2  # issues and pulls

    before = len(rig.transport.sent)
    await rig.sync()
    # every repository but the first is confirmed; every one that is not disabled is checked
    assert split(rig.transport, before) == (inventory + 6 + 6 + listings, token)
    assert inventory + 6 + 6 + listings == 28

    before = len(rig.transport.sent)
    await rig.reconcile()
    items = await rig.live()
    threads = {item for item in items if "/issue/" in item or "/pull/" in item}
    # what one read of each repository's evidence costs: for its ``repo`` item, and once more for
    # all its other items, whose threads cost 1 each (M05-22; the whole was 127)
    rates = {1001: 7, 1002: 1, 1003: 3, 1004: 3, 1005: 1, 1006: 1, 2001: 5}
    evidence = 2 * sum(rates.values()) + len(threads)
    assert len(threads) == 4
    # two items without text are new here: the name of each is asked once (M12-118)
    asked = 2
    assert split(rig.transport, before) == (inventory + 6 + listings + evidence + asked, token)
    assert inventory + 6 + listings + evidence == 68

    before = len(rig.transport.sent)
    await rig.reconcile()  # at rest nothing is asked
    assert split(rig.transport, before) == (inventory + 6 + listings + evidence, token)


@pytest.mark.parametrize("access", list(PERMISSIONS))
async def test_the_cost_of_a_new_attempt(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, access: str
) -> None:
    """The table of ``docs/work/M05-21.md`` decision 7: what a batch that stopped at a rate limit
    asks again for each entry that was applied before it."""
    # each entry is asked and written by itself: these are fewer than a group, and an entry that
    # waits for its question at a limit is not applied (``docs/work/M12-100.md`` decision 8)
    monkeypatch.setattr(group_size_calc, "MOST", 1)
    only = (ALPHA, EPSILON, BETA)
    async with org_rig(engine_url, tmp_path, monkeypatch, only=only) as rig:
        rig.transport.page = 100
        repo = rig.model.repos[ALPHA]
        repo.visibility = access.split()[0]
        repo.teams = [10] if access == "private with teams" else []
        # after ALPHA in a pass: a disabled repository, which is not synced, and one more
        rig.model.repos[BETA].disabled = True
        repo.threads[3] = Thread("issue", "Synthetic, goes")
        await rig.sync()
        reads = ItemReads()
        reads.install(rig, monkeypatch)
        rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
        rig.model.touch()
        rig.model.thread_404.add((ALPHA, 3))
        met = f"/repositories/{EPSILON}"
        rig.transport.limited = lambda url: FETCHING.get() and url.endswith(met)

        with pytest.raises(RateLimited):
            await rig.sync()
        files = [paths.file_id(ALPHA, name) for name in (b"README.md", b"added.md", b"moved.md")]
        again = [*files, paths.commit_id(ALPHA, rig.remotes.alpha["edit"])]
        states = [f"repo/{ALPHA}/issue/1", f"repo/{ALPHA}/pull/2", f"repo/{BETA}"]
        gone = f"repo/{ALPHA}/issue/3"
        deleted = [paths.file_id(ALPHA, name) for name in (b"move.md", b"gone.md")]
        for name in (*again, *states, gone):
            assert reads.requests[name] > 0, name
        for name in (gone, *deleted):
            assert (await rig.asset(name))[2]

        reads.clear()
        rig.transport.limited = None
        await rig.sync()
        cost = {"public": 2, "private": 4, "private with teams": 8}[access]
        assert {name: reads.requests[name] for name in again} == dict.fromkeys(again, cost)
        assert 0 < reads.requests[gone] <= 2
        assert not set(states + deleted) & {name for _, name in reads.asked}
