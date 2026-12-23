"""M05-20 criteria 5, 6 and 8 through the engine's sync and reconcile, on real PostgreSQL: a
repository that changes after the inventory of the pass was read. Each change of criterion 5 also
runs with a new inventory for every batch, and gives the same visibility. Visibility is decided
only through ``brain.permissions``. Synthetic data only."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import pytest

from brain.connectors.github import GitHubConnector, MirrorMoved, RateLimited
from brain.connectors.github import git_path_policy as paths
from brain.core import engine_source
from brain.core.connector_api import ChangeBatch, Checkpoint, Source
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing import services
from brain.testing.fake_git import add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import BETA, ELSEWHERE, ETA, ZETA, Thread
from tests.permissions.support import scope
from tests.permissions.support import user as subject_of

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

FIRST = BETA  # the source has this one, ``ETA`` (which changes) and ``ZETA``, in this order
ITEM = f"repo/{ETA}"
LISTING = "/orgs/synthetic-org/repos"
SUBJECTS: dict[str, tuple[str, ...]] = {
    "none": (),
    "other": (user(99),),
    "seven": (user(7),),
    "eight": (user(8),),
}
MOVED = "2026-05-03T10:00:00Z"
Step = Callable[[OrgRig], None]
Seen = dict[str, set[str]]  # the subjects that see each live item


@asynccontextmanager
async def rigged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "kept"
) -> AsyncIterator[OrgRig]:
    """A rig of its own; named ``fresh``, every batch reads the inventory, as before M05-20."""
    changes = GitHubConnector.changes

    async def fresh(
        self: GitHubConnector, source: Source, checkpoint: Checkpoint | None
    ) -> ChangeBatch:
        self._inventory.drop()
        return await changes(self, source, checkpoint)

    root = tmp_path / name
    root.mkdir()
    with monkeypatch.context() as patch, temporary_database(services.database_url()) as url:
        if name == "fresh":
            patch.setattr(GitHubConnector, "changes", fresh)
        async with org_rig(url, root, patch, only=(FIRST, ETA, ZETA)) as made:
            yield made


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[OrgRig]:
    async with rigged(tmp_path, monkeypatch) as made:
        yield made


async def seen(rig: OrgRig) -> Seen:
    """Every live item of the source and who sees it."""
    found: Seen = {}
    rows = await rig.rows(
        "SELECT external_id, id FROM assets WHERE deleted_at IS NULL AND source_id = %s",
        rig.source_id,
    )
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        for external_id, asset_id in rows:
            found[external_id] = set()
            for name, principals in SUBJECTS.items():
                subject = subject_of("alice", *principals)
                decision = await evaluator.decide(
                    conn,
                    subject,
                    scope(rig.source_id, principals=subject),
                    asset_id,
                    freshness=Freshness(30 * 86_400),
                )
                if decision.visible:
                    found[external_id].add(name)
    return found


def everything(rig: OrgRig) -> set[str]:
    """Every item of the source as it is built."""
    repos = rig.model.repos.values()
    return {
        *(f"repo/{repo.id}" for repo in repos),
        *(paths.file_id(repo.id, b"README.md") for repo in repos),
        *(paths.commit_id(repo.id, rig.remotes.heads[repo.id]) for repo in repos),
        *(f"repo/{repo.id}/{t.kind}/{n}" for repo in repos for n, t in repo.threads.items()),
    }


def when(rig: OrgRig, end: str, step: Step, *, nth: int = 1) -> list[int]:
    """Run ``step`` once, right before the ``nth`` request whose path ends with ``end``."""
    count = [0]

    async def hook(url: str) -> None:
        if url.split("?")[0].endswith(end):
            count[0] += 1
            if count[0] == nth:
                step(rig)

    rig.transport.hook = hook
    return count


# --- the changes of criterion 5 ---------------------------------------------------------------


def visibility(value: str, *, moved: bool = False) -> Step:
    def step(rig: OrgRig) -> None:
        rig.model.repos[ETA].visibility = value
        if moved:
            rig.model.changed[ETA] = {"updated_at": MOVED}

    return step


def unshared(*, moved: bool) -> Step:
    def step(rig: OrgRig) -> None:
        rig.model.repos[ETA].collaborators.remove(8)
        if moved:
            rig.model.changed[ETA] = {"updated_at": MOVED}

    return step


def transferred(rig: OrgRig) -> None:
    rig.model.repos[ETA].owner = ELSEWHERE


def deleted(rig: OrgRig) -> None:
    del rig.model.repos[ETA]


def switched(rig: OrgRig) -> None:
    rig.model.repos[ETA].default_branch = "other"


def nothing(_: OrgRig) -> None:
    return None


def bare(rig: OrgRig, *args: str) -> str:
    path = rig.remotes.paths[ETA]
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(path)}
    command = ["/usr/bin/git", f"--git-dir={path}", *args]
    return subprocess.run(command, env=env, capture_output=True, check=True).stdout.decode().strip()


async def new_items(rig: OrgRig) -> list[str]:
    """A new commit with a new file on ``main``, one more file on the branch ``other``, and a new
    issue. Their ids on ``main``: what the next pass reads even when the repository is unchanged."""
    path = rig.remotes.paths[ETA]
    first = rig.remotes.heads[ETA]
    (new,) = await add_commits(path, [{b"new.md": b"Synthetic new\n"}])
    (other,) = await add_commits(path, [{b"other.md": b"Synthetic other\n"}])
    bare(rig, "update-ref", "refs/heads/other", other)
    bare(rig, "update-ref", "refs/heads/main", new)
    assert first != new
    rig.model.repos[ETA].threads[2] = Thread("issue", "Synthetic new issue")
    return [
        paths.file_id(ETA, b"new.md"),
        paths.commit_id(ETA, new),
        f"{ITEM}/issue/2",
    ]


async def passed(rig: OrgRig, first: str, before: Step, change: Step) -> tuple[Seen, list[str]]:
    """The repository is synced as ``first`` (its visibility). ``before`` runs before the pass that
    is looked at, and ``change`` in it, right after the inventory of its first batch was read."""
    repo = rig.model.repos[ETA]
    repo.visibility, repo.collaborators = first, [7, 8]
    await rig.sync()
    new = await new_items(rig)
    before(rig)
    # The first request for the first repository is the check after its sync.
    asked = when(rig, f"/repositories/{FIRST}", change)
    await rig.sync()
    assert asked[0] > 0
    rig.transport.hook = None
    return await seen(rig), new


async def both(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    change: Step,
    before: Step = nothing,
    then: Callable[[OrgRig], Awaitable[None]] | None = None,
) -> tuple[Seen, list[str]]:
    """The outcome with what is kept, after a check that a new inventory per batch gives the same;
    ``then`` looks at the first of the two."""
    async with rigged(tmp_path, monkeypatch) as made:
        kept, new = await passed(made, first, before, change)
        if then is not None:
            await then(made)
    async with rigged(tmp_path, monkeypatch, "fresh") as made:
        fresh, _ = await passed(made, first, before, change)
    assert kept == fresh
    return kept, new


GRANTED = {"seven", "eight"}
EVERYONE = set(SUBJECTS)


@pytest.mark.parametrize("moved", [False, True])
async def test_public_to_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moved: bool
) -> None:
    found, new = await both(tmp_path, monkeypatch, "public", visibility("private", moved=moved))
    for item in (ITEM, *new):
        assert found[item] == GRANTED, item
    # as today: an item whose key does not change keeps its evidence until reconcile
    assert found[paths.file_id(ETA, b"README.md")] == EVERYONE


async def test_private_to_public(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def evidence(rig: OrgRig) -> None:
        assert await rig.current_evidence(ITEM) == ("known", ["public"])

    found, new = await both(tmp_path, monkeypatch, "private", visibility("public"), then=evidence)
    for item in (ITEM, *new):
        assert found[item] == EVERYONE, item


async def test_public_only_when_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Private, public and back, with ``updated_at`` unmoved."""
    found, _ = await both(
        tmp_path, monkeypatch, "private", visibility("private"), before=visibility("public")
    )
    items = [item for item in found if item == ITEM or item.startswith(f"{ITEM}/")]
    assert len(items) == 7
    for item in items:
        assert found[item] == GRANTED, item


async def test_public_only_when_confirmed(rig: OrgRig) -> None:
    """The same, seen as public by the confirmation and the reading after it only."""
    repo = rig.model.repos[ETA]
    repo.visibility, repo.collaborators = "private", [7, 8]
    await rig.sync()
    await new_items(rig)
    count = 0

    async def hook(url: str) -> None:
        nonlocal count
        if url.endswith(f"/repositories/{ETA}"):
            count += 1
            repo.visibility = "public" if count == 1 else "private"

    rig.transport.hook = hook
    await rig.sync()
    assert count > 2
    found = await seen(rig)
    for item in found:
        if item == ITEM or item.startswith(f"{ITEM}/"):
            assert not found[item] & {"none", "other"}, item


async def test_public_to_private_before_its_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the repository's sync and the reading of its threads: what is kept says public and
    was confirmed, so only the record that ``permissions()`` reads itself can tell."""
    outcomes = []
    for name in ("kept", "fresh"):
        async with rigged(tmp_path, monkeypatch, name) as made:
            made.model.repos[ETA].collaborators = [7, 8]
            await made.sync()
            new = await new_items(made)
            asked = when(made, f"/repositories/{ETA}/issues", visibility("private"))
            await made.sync()
            assert asked[0] > 0
            outcomes.append(await seen(made))
    kept, fresh = outcomes
    assert kept == fresh
    for item in new:
        assert kept[item] == GRANTED, item
    # as today: the repository item was reported before the change, and is read by the next pass
    assert kept[ITEM] == EVERYONE


async def test_a_collaborator_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found, new = await both(tmp_path, monkeypatch, "private", unshared(moved=True))
    for item in (ITEM, *new):
        assert found[item] == {"seven"}, item


async def test_a_collaborator_removed_with_nothing_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As today: the repository is unchanged, so its evidence waits for the next read."""

    async def reconciled(rig: OrgRig) -> None:
        await rig.reconcile()
        assert (await seen(rig))[ITEM] == {"seven"}

    found, new = await both(
        tmp_path, monkeypatch, "private", unshared(moved=False), then=reconciled
    )
    assert found[ITEM] == GRANTED
    for item in new:
        assert found[item] == {"seven"}, item


@pytest.mark.parametrize("change", [transferred, deleted])
async def test_a_repository_that_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Step
) -> None:
    async def reconciled(rig: OrgRig) -> None:
        assert (await rig.runs())[-1][1] == "succeeded"
        await rig.reconcile()
        assert await rig.live(ITEM) == set()

    found, new = await both(tmp_path, monkeypatch, "private", change, then=reconciled)
    assert found[ITEM] == GRANTED  # as today, until the reconcile
    assert not set(new) & set(found)


async def test_default_branch_switched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found, new = await both(tmp_path, monkeypatch, "private", switched)
    for item in (ITEM, *new, paths.file_id(ETA, b"other.md")):
        assert found[item] == GRANTED, item


# --- criterion 6: renamed ---------------------------------------------------------------------


def renamed(rig: OrgRig) -> None:
    rig.model.repos[ETA].name = "eta-2"
    rig.remotes.urls["https://github.com/synthetic-org/eta-2.git"] = rig.remotes.paths[ETA]


async def test_renamed_before_it_is_reached(rig: OrgRig) -> None:
    rig.remotes.urls["https://github.com/synthetic-org/eta-2.git"] = rig.remotes.paths[ETA]
    await rig.sync()
    when(rig, f"/repositories/{FIRST}", renamed)
    await rig.sync()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert (await rig.asset(ITEM))[1] == "synthetic-org/eta-2"


async def test_renamed_between_the_confirmation_and_the_check(rig: OrgRig) -> None:
    rig.remotes.urls["https://github.com/synthetic-org/eta-2.git"] = rig.remotes.paths[ETA]
    await rig.sync()
    when(rig, f"/repositories/{ETA}", renamed, nth=2)
    with pytest.raises(MirrorMoved):
        await rig.sync()
    assert (await rig.runs())[-1][1] == "failed"
    fetcher = engine_source.fetcher_factory(rig.settings, rig.source_id)
    mirrors = engine_source.mirrors_factory(rig.settings, rig.source_id, fetcher)
    assert await mirrors.open(f"r{ETA}") is None
    assert await mirrors.open(f"r{FIRST}") is not None
    await rig.sync()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert (await rig.asset(ITEM))[1] == "synthetic-org/eta-2"
    assert await rig.live() >= everything(rig)


# --- criterion 8: a rate limit in ``changes`` -------------------------------------------------

LIMITS: dict[str, tuple[str, int]] = {
    "inventory": (LISTING, 1),
    "inventory-again": (LISTING, 2),  # one page a reading
    "confirmation": (f"/repositories/{ETA}", 1),
    "check": (f"/repositories/{ETA}", 2),
    "threads": (f"/repositories/{ETA}/issues", 1),
}


@pytest.mark.parametrize("place", list(LIMITS))
async def test_a_rate_limit_fails_the_run(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    end, nth = LIMITS[place]
    count = 0
    if place == "inventory-again":

        def edited(rig: OrgRig) -> None:
            rig.model.changed[ETA] = {"description": "Synthetic, edited"}

        when(rig, f"/repositories/{FIRST}", edited)

    def limited(url: str) -> bool:
        nonlocal count
        count += url.split("?")[0].endswith(end)
        return count >= nth  # and every request after it, as the source would answer

    rig.transport.limited = limited
    with pytest.raises(RateLimited):
        await rig.sync()
    assert (await rig.runs())[-1][1] == "failed"
    assert await rig.one("SELECT count(*) FROM asset_revisions WHERE crawl_status = 'failed'") == 0
    assert await rig.one("SELECT count(*) FROM permission_evidence WHERE status = 'error'") == 0
    committed = await rig.checkpoint()
    assert (committed is None) == (place == "inventory")
    rig.transport.limited, rig.transport.hook = None, None

    began: list[str | None] = []
    changes = GitHubConnector.changes

    async def spied(
        self: GitHubConnector, source: Source, checkpoint: Checkpoint | None
    ) -> ChangeBatch:
        began.append(None if checkpoint is None else checkpoint.value)
        return await changes(self, source, checkpoint)

    monkeypatch.setattr(GitHubConnector, "changes", spied)
    await rig.sync()
    assert began[0] == committed
    assert (await rig.runs())[-1][1] == "succeeded"
    assert await rig.live() >= everything(rig)
