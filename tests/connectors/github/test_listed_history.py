"""The listed link of each kind of entry, who is told the history of a repository and at which
head, what that costs and that the loop gets its turns (``docs/work/M05-26.md`` criteria 5, 6, 7,
9, 10 and decisions 2 and 7). Real Git repositories; PostgreSQL where the core is asked.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import (
    GitHubConnector,
    changes_pass,
    repository_listing,
    thread_listings,
)
from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.sync_errors import RepositoryDenied
from brain.connectors.github.thread_listings import Thread, discovered_item
from brain.connectors.github.thread_policy import ThreadId
from brain.core.connector_api import ItemRef, Mirror
from brain.testing import services
from brain.testing.fake_git import Commit, Executable, Submodule, Symlink, add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import (
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, BETA
from tests.connectors.github.org_git import point
from tests.connectors.github.rewrite_support import (
    CELLAR,
    INDEX,
    JOINED,
    README,
    TEXT,
    answers,
    file_id,
    one_result,
    passes,
    push,
    rewrite,
)
from tests.connectors.github.sync_support import ok, record, repo_url

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

WEB = "https://github.com/synthetic-org/synthetic-repo-1001"
SUBMODULE = "c" * 40
LIMIT = 4096


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, only=[ALPHA]) as made:
        yield made


def replayed(tmp_path: Path, **kwargs: Any) -> Any:
    value = record(1001)
    exchanges = [*listing(value, times=4), ok(repo_url(1001), value, times=4)]
    return git_run(tmp_path, exchanges, {git_url(name_of(1001)): tmp_path / "r.git"}, **kwargs)


# --- criterion 5: each kind of entry --------------------------------------------------------------

LONG = b"/".join([b"a" * 200] * 11)  # an id over the key bound
DEEP = b"/".join([b"b" * 198] * 10)  # an id within it, a link over the link bound


async def test_the_listed_link_of_each_kind_of_entry(tmp_path: Path) -> None:
    head = (
        await repository(
            tmp_path / "r.git",
            [
                {
                    b"plain name.md": b"# synthetic\n",
                    b"run.sh": Executable(b"echo synthetic\n"),
                    b"link": Symlink(b"plain name.md"),
                    b"sub": Submodule(SUBMODULE),
                    b"big.txt": b"x" * (LIMIT + 1),
                    DEEP: b"deep\n",
                    LONG: b"long\n",
                }
            ],
        )
    )[0]
    built = replayed(tmp_path, max_item_bytes=LIMIT)
    discovery = await built.connector.discover(built.source)
    found = items_of(discovery, 1001)

    def listed(path: bytes) -> str | None:
        link: str | None = found[paths.file_id(1001, path)].canonical_url
        return link

    blob = f"{WEB}/blob/{head}/"
    assert listed(b"plain name.md") == blob + "plain%20name.md"
    assert listed(b"run.sh") == blob + "run.sh"
    assert listed(b"link") == blob + "link"
    assert listed(b"sub") == f"{WEB}/commit/{head}"
    assert listed(b"big.txt") == blob + "big.txt"
    assert len(blob + paths.escape(DEEP)) > paths.MAX_LINK_CHARS
    assert listed(DEEP) == f"{WEB}/commit/{head}"
    assert found[paths.digest_id(1001, LONG)].canonical_url is None
    assert all(item.canonical_url is None for key, item in found.items() if "/commit/" in key)
    for path in (b"plain name.md", b"run.sh", DEEP):
        item = found[paths.file_id(1001, path)]
        fetched = await built.connector.fetch(built.source, item.ref)
        assert fetched.canonical_url == item.canonical_url
    (collection,) = discovery.collections
    assert collection.history is not None


# --- criteria 6 and 9, decision 2: who is told, at which head -------------------------------------


async def several_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    remote = tmp_path / "r.git"
    await repository(remote, [{b"a.md": b"a\n", b"b.md": b"b\n", b"c.md": b"c\n"}])
    monkeypatch.setattr(changes_pass, "GIT_CHANGES_PER_BATCH", 1)
    return replayed(tmp_path)


async def test_every_batch_of_a_git_list_tells_the_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = await several_batches(tmp_path, monkeypatch)
    batches = await drain(built.connector, built.source)
    listed = [b for b in batches if any("/file/" in c.external_id for c in b.changes)]
    assert len(listed) >= 3
    told = {b.histories for b in batches if b.histories}
    ((collection, name),) = told.pop()
    assert not told
    assert collection == "repo/1001"
    assert all(b.histories == ((collection, name),) for b in listed)


async def test_a_batch_after_the_mirror_moved_is_told_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name is asked for with the head of the batch: asked with the head of now, the links of
    the former head would be stored under the name of the new history."""
    remote = tmp_path / "r.git"
    shas = await repository(remote, [{b"a.md": b"a\n"}, {b"b.md": b"b\n", b"c.md": b"c\n"}])
    monkeypatch.setattr(changes_pass, "GIT_CHANGES_PER_BATCH", 1)
    built = replayed(tmp_path)
    first = await built.connector.changes(built.source, None)
    second = await built.connector.changes(built.source, first.next_checkpoint)
    assert second.histories
    point(remote, shas[0])
    await add_commits(remote, [Commit({b"d.md": b"other\n"})])
    await built.connector.discover(built.source)  # the mirror moves to the new head
    later = await built.connector.changes(built.source, second.next_checkpoint)
    assert any("/file/" in c.external_id for c in later.changes)
    assert later.histories == ()


@pytest.mark.parametrize("denied", [True, False])
async def test_a_denied_repository_is_told_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, denied: bool
) -> None:
    """Also one whose Git list the same batch has reported (decision 2)."""
    await repository(tmp_path / "r.git", [{b"a.md": b"a\n"}])
    built = replayed(tmp_path)
    first = await built.connector.changes(built.source, None)

    async def threads(*_: Any) -> list[Thread]:
        if denied:
            raise RepositoryDenied()
        return []

    monkeypatch.setattr(changes_pass, "repository_threads", threads)
    batch = await built.connector.changes(built.source, first.next_checkpoint)
    assert any("/file/" in c.external_id for c in batch.changes) is not denied
    assert batch.partial is denied
    assert [c for c, _ in batch.histories] == ([] if denied else ["repo/1001"])


async def test_a_denied_repository_is_listed_without_a_history(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = thread_listings.repository_threads

    async def threads(client: Any, settings: Any, repository: Any) -> list[Thread]:
        if repository.id == ALPHA:
            raise RepositoryDenied()
        return list(await real(client, settings, repository))

    async with org_rig(engine_url, tmp_path, monkeypatch, only=[ALPHA, BETA]) as rig:
        monkeypatch.setattr(repository_listing, "repository_threads", threads)
        await rig.reconcile()
        rows = await rig.rows(
            "SELECT external_id, history IS NULL FROM collections WHERE source_id = %s",
            rig.source_id,
        )
        assert dict(rows)["repo/1001"] is True
        assert dict(rows)["repo/1002"] is False


# --- criterion 10: every collection with a pinned link is named -----------------------------------


@pytest.mark.parametrize("first", ["sync", "reconcile"])
async def test_every_collection_with_a_pinned_link_is_named(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    async with org_rig(engine_url, tmp_path, monkeypatch) as rig:
        await (rig.sync if first == "sync" else rig.reconcile)()
        rows = await rig.rows(
            "SELECT c.external_id, c.history FROM assets a JOIN collections c "
            "ON c.id = a.collection_id WHERE a.source_id = %s "
            "AND (a.canonical_url LIKE %s OR a.canonical_url LIKE %s)",
            rig.source_id,
            "%/blob/%",
            "%/commit/%",
        )
        assert rows
        assert {external for external, history in rows if history is None} == set()


# --- criterion 7: cost ----------------------------------------------------------------------------


async def test_the_cost_of_a_pass_in_which_nothing_was_pushed(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await push(rig, {README: INDEX, CELLAR: TEXT})
    await passes(rig)
    asked: list[str] = []
    fetched: list[str] = []
    history, fetch = Mirror.history, GitHubConnector.fetch

    async def counted(self: Mirror, head: str) -> str | None:
        asked.append(head)
        return await history(self, head)

    async def fetching(self: GitHubConnector, source: Any, ref: ItemRef) -> Any:
        fetched.append(ref.external_id)
        return await fetch(self, source, ref)

    monkeypatch.setattr(Mirror, "history", counted)
    monkeypatch.setattr(GitHubConnector, "fetch", fetching)
    # A sync has two batches that tell the name (decision 2): the one that syncs, and the one
    # that goes on in the Git list.
    for run, reads in ((rig.sync, 2), (rig.reconcile, 1)):
        asked.clear()
        fetched.clear()
        await run()
        assert len(asked) == reads  # one repository
        assert [ext for ext in fetched if "/file/" in ext] == []
    # A rewrite: the file that stayed as it was is not fetched again.
    await rewrite(rig, {README: INDEX, CELLAR: TEXT, b"new.md": b"new\n"})
    rig.model.touch()
    fetched.clear()
    await rig.sync()
    await rig.reconcile()
    assert file_id(CELLAR) not in fetched
    assert file_id(b"new.md") in fetched


async def test_the_loop_gets_a_turn_for_every_thousand_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads = [
        Thread(ThreadId("issue", 1001, number), {"title": "synthetic"}, "0" * 64)
        for number in range(1, 100_001)
    ]
    built = [0]
    seen = [0]

    async def listed(*_: Any) -> list[Thread]:
        return threads

    async def no_git(*_: Any) -> tuple[list[Any], None]:
        return [], None

    def counted(facts: Any) -> Any:
        built[0] += 1
        return discovered_item(facts)

    monkeypatch.setattr(repository_listing, "repository_threads", listed)
    monkeypatch.setattr(repository_listing, "discovered_git", no_git)
    monkeypatch.setattr(repository_listing, "discovered_item", counted)

    async def watch() -> None:
        while True:
            seen.append(built[0])
            await asyncio.sleep(0)

    await repository(tmp_path / "r.git", [{b"a.md": b"a\n"}])
    made = replayed(tmp_path)
    watcher = asyncio.create_task(watch())
    try:
        await made.connector.discover(made.source)
    finally:
        watcher.cancel()
    seen.append(built[0])
    assert built[0] == len(threads)
    assert max(b - a for a, b in itertools.pairwise(seen)) <= 1000


# --- criteria 6 and 11 ----------------------------------------------------------------------------


async def test_files_fetched_over_several_batches_are_cited_until_a_rewrite(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(changes_pass, "GIT_CHANGES_PER_BATCH", 1)
    caplog.set_level(logging.DEBUG, logger="brain")
    last = b"zz.md"
    then = await push(rig, {README: INDEX, CELLAR: TEXT, last: b"keeps the medlar.\n"})
    await passes(rig)
    ext, older = file_id(last), paths.revision(paths.blob_id(b"keeps the medlar.\n", 40))
    now = await push(rig, {last: b"keeps the quince.\n"})
    await passes(rig)
    async with answers(rig) as seen:
        kept = one_result((await seen.read(JOINED, ext, older))[0])["citation"]["link"]
        assert then in kept
        head = await rewrite(rig, {README: INDEX, CELLAR: TEXT, last: b"keeps the quince.\n"})
        await passes(rig)
        closed = one_result((await seen.read(JOINED, ext, older))[0])["citation"]["link"]
        assert head in closed
    logged = [r.getMessage() for r in caplog.records if r.name.startswith("brain")]
    for private in (then, now, head, "zz.md", "cellar", "synthetic-org"):
        assert not [line for line in logged if private in line]
