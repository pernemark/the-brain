"""An item of a repository that is cleaned and then opened between the read of its content and of
its permissions is not given to the new readers with the old content (``docs/work/M12-100.md``
criterion 3 and amendment 2), over the real ``sync`` and ``reconcile`` and the real mirror.
Synthetic."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github.connector import GitHubConnector
from brain.core.connector_api import ConnectorError, ItemTooLarge
from brain.testing import services
from brain.testing.fake_git import add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.files.moved_scene import place
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.support import team, user
from tests.connectors.opened_between import before_permissions
from tests.connectors.over_limit import not_under_its_earlier_name, seen_when_not_renamed

from .kit_scenario import README
from .org_fake import ALPHA
from .org_git import point

pytestmark = pytest.mark.anyio

ISSUE = f"repo/{ALPHA}/issue/1"
READER, NEW = team(10), user(999)


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, only=(ALPHA,)) as made:
        made.remotes.push(ALPHA, made.remotes.alpha["edit"])
        await made.sync()
        await made.reconcile()
        yield made


def make_public(rig: OrgRig) -> None:
    rig.model.repos[ALPHA].visibility = "public"
    rig.model.touch()


async def run(rig: OrgRig, handler: str) -> None:
    await (rig.sync() if handler == "sync" else rig.reconcile())


async def settled(rig: OrgRig) -> None:
    await rig.sync()
    await rig.reconcile()


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_an_issue(rig: OrgRig, monkeypatch: pytest.MonkeyPatch, handler: str) -> None:
    assert await rig.visible(ISSUE, READER)
    assert not await rig.visible(ISSUE, NEW)
    old = (await rig.current_revision(ISSUE))[0]
    rig.model.repos[ALPHA].threads[1].body = "with the SECRET"
    if handler == "sync":
        rig.model.touch()

    def clean_and_open() -> None:
        rig.model.repos[ALPHA].threads[1].body = "clean"
        make_public(rig)

    done = before_permissions(monkeypatch, GitHubConnector, clean_and_open)
    await run(rig, handler)
    assert done
    seen = await rig.visible(ISSUE, NEW)
    held = (await rig.current_revision(ISSUE))[0]
    await settled(rig)
    assert await rig.visible(ISSUE, NEW)
    new = (await rig.current_revision(ISSUE))[0]
    assert new != old
    if seen:
        assert held == new


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_a_file_whose_history_was_rewritten(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    assert await rig.visible(README, READER)
    assert not await rig.visible(README, NEW)
    path = rig.model.git[ALPHA]
    held = (await rig.current_revision(README))[0]
    if handler == "sync":  # something for the sync to read
        await add_commits(path, [{b"README.md": b"# with the SECRET\n"}])
        rig.model.touch()

    async def rewrite_and_open() -> None:
        point(path, rig.remotes.alpha["first"])
        await add_commits(path, [{b"README.md": b"# clean\n"}])
        make_public(rig)

    done = before_permissions(monkeypatch, GitHubConnector, rewrite_and_open)
    await run(rig, handler)
    assert done
    if await rig.visible(README, NEW):
        assert (await rig.current_revision(README))[0] != held
    assert await rig.visible(README, READER)
    await settled(rig)
    assert await rig.visible(README, NEW)
    assert (await rig.current_revision(README))[0] != held


async def test_a_file_after_an_ordinary_commit_is_seen(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub still gives the file at the commit that is held, so the new reader sees it."""
    path = rig.model.git[ALPHA]

    async def commit_and_open() -> None:
        await add_commits(path, [{b"new.md": b"# new\n"}])
        make_public(rig)

    done = before_permissions(monkeypatch, GitHubConnector, commit_and_open)
    await rig.reconcile()
    assert done
    assert await rig.visible(README, NEW)


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_a_repository_renamed_and_then_opened(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    """A new reader sees neither the old path, title or link nor the text until the next sync;
    whoever had the item keeps it."""
    items = [README, f"repo/{ALPHA}/issue/1"]
    before = [await rig.asset(ext) for ext in items]

    def rename_and_open() -> None:
        repo = rig.model.repos[ALPHA]
        urls = rig.remotes.urls
        urls[f"https://github.com/{repo.owner}/renamed.git"] = urls[
            f"https://github.com/{repo.owner}/{repo.name}.git"
        ]
        repo.name = "renamed"
        make_public(rig)

    done = before_permissions(monkeypatch, GitHubConnector, rename_and_open)
    if handler == "sync":
        rig.model.touch()
    await run(rig, handler)
    assert done
    for ext, held in zip(items, before, strict=True):
        assert await rig.visible(ext, READER), ext
        if await rig.visible(ext, NEW):
            assert (await rig.asset(ext))[1] != held[1], ext
    await settled(rig)
    for ext, held in zip(items, before, strict=True):
        assert await rig.visible(ext, NEW), ext
        assert (await rig.asset(ext))[1] != held[1], ext


@pytest.mark.parametrize("error", [ConnectorError, ItemTooLarge])
@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_a_repository_renamed_and_opened_and_not_fetched(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, handler: str, error: type[Exception]
) -> None:
    """Amendment, point 7: no new reader gets the file, over two reconciles in which no ``fetch``
    of it brings content, and after the first that works everybody sees it at its new place."""
    before = await place(rig, README)
    repo = rig.model.repos[ALPHA]
    urls = rig.remotes.urls
    urls[f"https://github.com/{repo.owner}/renamed.git"] = urls[
        f"https://github.com/{repo.owner}/{repo.name}.git"
    ]
    repo.name = "renamed"
    make_public(rig)
    real = GitHubConnector.fetch

    async def failing(self: GitHubConnector, source: Any, ref: Any) -> Any:
        raise error("synthetic")

    monkeypatch.setattr(GitHubConnector, "fetch", failing)
    rig.model.touch()
    for step in [*([handler] if handler == "sync" else []), "reconcile", "reconcile"]:
        await run(rig, step)
        assert await place(rig, README) == before
        assert not await rig.visible(README, NEW)
        assert await rig.visible(README, READER)
    monkeypatch.setattr(GitHubConnector, "fetch", real)
    await settled(rig)
    assert await rig.visible(README, NEW)
    assert await rig.visible(README, READER)
    assert (await rig.asset(README))[1] != before[0]


# --- a file over the size limit (docs/work/M12-118.md criteria 3 and 4) ------------------------


LIMIT = 50_000  # of one answer of the REST API too


async def grow(rig: OrgRig) -> None:
    await add_commits(rig.model.git[ALPHA], [{b"README.md": b"x" * (2 * LIMIT)}])
    rig.model.touch()


async def test_a_file_over_the_limit_that_was_not_renamed_is_seen(rig: OrgRig) -> None:
    await grow(rig)
    await seen_when_not_renamed(
        rig, README, lambda: rig.visible(README, NEW), lambda: make_public(rig), LIMIT
    )


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_a_file_over_the_limit_is_not_seen_under_its_earlier_name(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    def rename() -> None:
        repo = rig.model.repos[ALPHA]
        urls = rig.remotes.urls
        urls[f"https://github.com/{repo.owner}/renamed.git"] = urls[
            f"https://github.com/{repo.owner}/{repo.name}.git"
        ]
        repo.name = "renamed"
        rig.model.touch()

    await grow(rig)
    await not_under_its_earlier_name(
        rig,
        monkeypatch,
        GitHubConnector,
        handler,
        README,
        lambda: rig.visible(README, NEW),
        lambda: make_public(rig),
        rename,
        rig.model.touch,
        LIMIT,
    )
