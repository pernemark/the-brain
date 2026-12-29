"""M05-24 criteria 8 and 9: what a team inherits is read twice before it counts, so a team that
never had a repository is not named because its teams and the organisation's tree are two listings.

The first scenes go through the real reconcile (real PostgreSQL); the random one asks the
connector. Visibility is decided only through ``brain.permissions``. Synthetic organisations."""

from __future__ import annotations

import random
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from brain.connectors.github import GitHubConnector, repository_policy
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import ItemRef
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import source, team, token_settings, user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, ORG, GitHubModel, OrgTransport
from tests.connectors.github.org_git import build
from tests.connectors.github.rest_support import Reads

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
FILE = paths.file_id(ALPHA, b"README.md")
TREE = f"/orgs/{ORG}/teams"
TEAMS = f"/repositories/{ALPHA}/teams"
NEVER = 20  # the team that is put below the repository's team


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    model = GitHubModel()
    model.tree[ORG] = {10: None, 11: 10, NEVER: None, 40: None, 50: None}
    model.repos[ALPHA].teams = [10, 40, 50]
    async with org_rig(engine_url, tmp_path, monkeypatch, only=(ALPHA,), model=model) as made:
        yield made


def _repository_lost(model: GitHubModel) -> None:
    model.repos[ALPHA].teams = [40, 50]
    model.tree[ORG][NEVER] = 10


def _put_below(model: GitHubModel) -> None:
    model.tree[ORG][NEVER] = 10


def _taken_away(model: GitHubModel) -> None:
    model.repos[ALPHA].teams = [40, 50]


def _between_pages(model: GitHubModel) -> None:
    model.tree[ORG][11] = None  # team 11 leaves team 10, and the other team goes below it
    model.tree[ORG][NEVER] = 11


# what happens at which request (the path, the page and which time) of each reading
Scene = tuple[tuple[str, str, int, Callable[[GitHubModel], None]], ...]
SCENES: dict[str, Scene] = {
    "between the teams and the tree": ((TREE, "", 1, _repository_lost),),
    "below first, then taken away": ((TREE, "", 1, _put_below), (TEAMS, "", 2, _taken_away)),
    "between two pages of the tree": ((TREE, "page=2", 1, _between_pages),),
}


def _play(rig: OrgRig, scene: Scene) -> list[str]:
    """Every reading of the repository's listings starts from the same state and meets ``scene``."""
    model = rig.model
    tree, teams = dict(model.tree[ORG]), list(model.repos[ALPHA].teams)
    times: dict[tuple[str, str], int] = {}
    done: list[str] = []

    async def hook(url: str) -> None:
        parts = urlsplit(url)
        if parts.path.endswith("/collaborators"):  # the first listing of a reading
            model.tree[ORG] = dict(tree)
            model.repos[ALPHA].teams = list(teams)
            times.clear()
        page = "page=2" if "&page=2" in parts.query else ""
        times[parts.path, page] = times.get((parts.path, page), 0) + 1
        for path, at, time, act in scene:
            if (parts.path, page, times[parts.path, page]) == (path, at, time):
                act(model)
                done.append(path)

    rig.transport.hook = hook
    return done


@pytest.mark.parametrize("name", list(SCENES))
async def test_a_team_that_never_had_the_repository_is_not_let_in(rig: OrgRig, name: str) -> None:
    await rig.sync()
    for item in (ITEM, FILE):
        assert await rig.visible(item, team(10))
        assert not await rig.visible(item, team(NEVER))
    done = _play(rig, SCENES[name])
    await rig.reconcile()
    assert done
    for item in (ITEM, FILE):
        assert not await rig.visible(item, team(NEVER))
        assert await rig.visible(item, team(40))
        assert await rig.visible(item, team(50))


def _readers(model: GitHubModel) -> set[str]:
    """Who may read the repository at this moment."""
    repo, tree = model.repos[ALPHA], model.tree[ORG]
    found = {user(n) for n in repo.collaborators}
    for name in tree:
        above: int | None = name
        while above is not None:
            if above in repo.teams:
                found.add(team(name))
                break
            above = tree[above]
    return found


class Changes:
    """Random changes between any two requests. Nothing that was taken away comes back, so no
    name may be given that could not read at some moment."""

    def __init__(self, model: GitHubModel, chance: random.Random) -> None:
        self.model, self.chance = model, chance
        self.teams = list(range(10, 19))
        tree = {10: None, **{n: chance.choice([None, *range(10, n)]) for n in self.teams[1:]}}
        model.tree[ORG] = tree
        repo = model.repos[ALPHA]
        repo.teams = chance.sample(self.teams, 3)
        repo.collaborators = chance.sample(range(101, 109), 3)
        self.parents = set(tree.items())
        self.named = set(repo.teams)
        self.persons = set(repo.collaborators)
        self.had: set[str] = set()

    async def __call__(self, url: str) -> None:
        if self.chance.random() < 0.6:
            self._change()
        self.had |= _readers(self.model)

    def _change(self) -> None:
        repo, tree = self.model.repos[ALPHA], self.model.tree[ORG]
        kind = self.chance.choice(["move", "move", "drop", "name", "person"])
        if kind == "move":  # only below a team with a lower number: never a cycle
            child = self.chance.choice(self.teams[1:])
            free = [p for p in (None, *range(10, child)) if (child, p) not in self.parents]
            if free:
                tree[child] = self.chance.choice(free)
                self.parents.add((child, tree[child]))
        elif kind == "drop" and repo.teams:
            repo.teams.remove(self.chance.choice(repo.teams))
        elif kind == "name" and set(self.teams) - self.named:
            new = self.chance.choice(sorted(set(self.teams) - self.named))
            repo.teams.append(new)
            self.named.add(new)
        elif kind == "person":
            new = self.chance.choice(range(101, 130))
            if new in repo.collaborators:
                repo.collaborators.remove(new)
            elif new not in self.persons:
                repo.collaborators.append(new)
                self.persons.add(new)


async def test_nobody_is_named_who_never_had_it(tmp_path: Path) -> None:
    model = GitHubModel()
    model.repos = {ALPHA: model.repos[ALPHA]}
    remotes = await build(model, tmp_path)
    (tmp_path / "mirrors").mkdir()
    read = 0
    for seed in range(3000):
        model.repos[ALPHA].teams = []
        transport = OrgTransport(model)
        changes = Changes(model, random.Random(seed))
        transport.hook = changes
        built = source(transport, remotes, tmp_path / "mirrors", token_settings(), Reads().reader())
        record = model.record(model.repos[ALPHA])
        ref = ItemRef(ITEM, "synthetic-org/alpha", repository_policy.revision(record))
        evidence = await GitHubConnector().permissions(built, ref)
        assert evidence.at_one_moment
        assert {p.value for p in evidence.principals} <= changes.had, seed
        read += bool(evidence.principals)
    assert read > 2500  # the readings name somebody: the rule is not kept by saying nothing
