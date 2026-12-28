"""M05-25 criteria 1, 2, 3, 6 and 8: what a thread's text names gets another name, and no
``updated_at`` moves. Through the real sync and reconcile, over HTTP and MCP. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github.thread_policy import external_id
from brain.core.catalog import secret_bindings, sources
from brain.core.secret_binding_policy import config_digest
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.app_support import captured_logs
from tests.connectors.github.budget_support import ItemReads
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, ORG, ORG2, Thread
from tests.connectors.github.rest_support import SECRET_NAME
from tests.connectors.github.sync_support import config
from tests.connectors.github.test_thread_revisions import AGREE, COMMENTS, KINDS, LIMIT
from tests.mcp.older_support import BEFORE, extract, readers

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

MEMBER, GUEST = user(7), user(9)  # the guest becomes a collaborator later
ISSUE, PULL = external_id("issue", ALPHA, 1), external_id("pull", ALPHA, 2)
THREADS = {ISSUE: ("issues/1", "#1"), PULL: ("pull/2", "#2")}
RENAMED, NEW_ORG = "synthetic-cellars", "synthetic-org-renamed"
AUTHOR, NEW_AUTHOR = "synthetic-author", "synthetic-author-renamed"
LABEL, NEW_LABEL = "synthetic-medlar", "synthetic-quince"
TITLES = {1: "Synthetic title canary one", 2: "Synthetic title canary two"}
BODY = "Synthetic body canary"
# What no log record has.
HIDDEN = (*TITLES.values(), BODY, RENAMED, NEW_ORG, NEW_AUTHOR, NEW_LABEL, "alpha")


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, only=[ALPHA]) as made:
        made.transport.page = 100
        for number, thread in made.model.repos[ALPHA].threads.items():
            thread.title, thread.body = TITLES[number], BODY
            name(thread, AUTHOR, LABEL)
        yield made


def name(thread: Thread, author: str, label: str) -> None:
    thread.fields = {"user": {"login": author, "id": 1}, "labels": [{"name": label}]}


def moved(rig: OrgRig) -> None:
    """The mirror of the repository is at the address of its new full name."""
    repo = rig.model.repos[ALPHA]
    address = f"https://github.com/{repo.owner}/{repo.name}.git"
    rig.remotes.urls[address] = rig.remotes.paths[ALPHA]


async def rename(rig: OrgRig) -> None:
    rig.model.repos[ALPHA].name = RENAMED
    moved(rig)


async def transfer(rig: OrgRig) -> None:
    """A team of one organisation has no part in a repository of another."""
    rig.model.repos[ALPHA].owner = ORG2
    rig.model.repos[ALPHA].teams = [30]
    moved(rig)


async def new_organisation_login(rig: OrgRig) -> None:
    """GitHub answers to the new login, and the operator has it in the source's settings."""
    rig.model.new_login(ORG, NEW_ORG)
    moved(rig)
    async with rig.pool.connection() as conn:
        source = await sources.get(conn, rig.source_id)
        assert source is not None
        told = await sources.upsert(
            conn,
            name=source.name,
            connector_type="github",
            config=config(orgs=((NEW_ORG, 500), (ORG2, 600))),
            schedule=source.schedule,
            reconcile_schedule=source.reconcile_schedule,
        )
        await secret_bindings.bind(
            conn,
            told.id,
            [SECRET_NAME],
            expected_config_digest=config_digest(told.connector_type, told.config),
            settings_named=None,
        )


async def new_author_and_label(rig: OrgRig) -> None:
    """Of the issue the author alone, of the pull request the label alone."""
    threads = rig.model.repos[ALPHA].threads
    name(threads[1], NEW_AUTHOR, LABEL)
    name(threads[2], AUTHOR, NEW_LABEL)


def lines(field: str, was: str, now: str) -> tuple[str, str]:
    return f"{field}: {was}\n", f"{field}: {now}\n"


def of_repository(full: str) -> dict[str, tuple[str, str]]:
    return dict.fromkeys(THREADS, lines("Repository", f"{ORG}/alpha", full))


# The change, the repository's full name after it, and the line of each text before and after it.
Change = tuple[Callable[[OrgRig], Awaitable[None]], str, dict[str, tuple[str, str]]]
CHANGES: dict[str, Change] = {
    "renamed": (rename, f"{ORG}/{RENAMED}", of_repository(f"{ORG}/{RENAMED}")),
    "transferred": (transfer, f"{ORG2}/alpha", of_repository(f"{ORG2}/alpha")),
    "organisation": (new_organisation_login, f"{NEW_ORG}/alpha", of_repository(f"{NEW_ORG}/alpha")),
    "author and label": (
        new_author_and_label,
        f"{ORG}/alpha",
        {ISSUE: lines("Author", AUTHOR, NEW_AUTHOR), PULL: lines("Labels", LABEL, NEW_LABEL)},
    ),
}


async def place(rig: OrgRig, ext: str) -> tuple[Any, ...]:
    """What the catalog has of the item: path, title, and the link of its current revision."""
    found: tuple[Any, ...] = await rig.one(
        "SELECT a.path, a.title, r.canonical_url FROM assets a "
        "JOIN asset_revisions r ON r.id = a.current_revision_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return found


@pytest.mark.parametrize("first", ["sync", "reconcile"])
@pytest.mark.parametrize("change", CHANGES)
async def test_the_threads_stay_and_have_the_new_name(
    rig: OrgRig, change: str, first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply, full, texts = CHANGES[change]
    await rig.sync()
    await rig.reconcile()
    before = {ext: (await rig.current_revision(ext))[0] for ext in THREADS}
    reads = ItemReads()
    reads.install(rig, monkeypatch)
    await apply(rig)
    runs = {"sync": rig.sync, "reconcile": rig.reconcile}
    other = "reconcile" if first == "sync" else "sync"
    with captured_logs() as logs:
        for count, run in enumerate((first, first, first, other, other)):
            reads.clear()
            await runs[run]()
            fetched = {ext for method, ext in reads.asked if method == "fetch"}
            assert fetched & set(THREADS) == (set(THREADS) if count == 0 else set())
            await extract(rig)
            async with readers(rig, [MEMBER], [GUEST]) as seen:
                for ext, (rest, mark) in THREADS.items():
                    revision, status = await rig.current_revision(ext)
                    assert status == "fetched"
                    assert revision != before[ext]
                    title = f"{full}{mark}: {TITLES[int(mark[1:])]}"
                    link = f"https://github.com/{full}/{rest}"
                    assert await place(rig, ext) == (f"{full}/{rest}", title, link)
                    assert await rig.visible(ext, MEMBER)
                    assert not await rig.visible(ext, GUEST)
                    text = await seen.text(BEFORE, ext)
                    was, now = texts[ext]
                    assert now in text
                    assert was not in text
                    assert "Synthetic comment 1" in text
    written = logs.getvalue()
    assert written
    assert not [found for found in HIDDEN if found in written]
    assert await rig.rows("SELECT 1 FROM asset_revisions WHERE crawl_status = 'failed'") == []


async def test_the_former_name_is_for_who_could_read_it(rig: OrgRig) -> None:
    """Criterion 6: the revision of before the renaming, and a reader who was let in after it."""
    await rig.sync()
    await rig.reconcile()
    await extract(rig)
    older = {ext: (await rig.current_revision(ext))[0] for ext in THREADS}
    assert GUEST not in (await rig.current_evidence(ISSUE))[1]
    await rename(rig)
    await rig.sync()
    rig.model.repos[ALPHA].collaborators.append(9)
    await rig.sync()
    await rig.reconcile()
    async with readers(rig, [MEMBER], [GUEST]) as seen:
        for ext in THREADS:
            await seen.only_for_before(ext, older[ext], f"{ORG}/alpha", f"{ORG}/{RENAMED}")


async def test_no_later_reconcile_reads_a_thread(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 3: whatever differs between the listing and the record, the engine agrees that
    the thread it holds is the one listed."""
    rig.transport.page = 1  # a page of the API is under the size limit of an item too
    settings = rig.env.settings.model_copy(update={"max_item_bytes": LIMIT})
    rig.env = dataclasses.replace(rig.env, settings=settings)
    cases = [(kind, *values) for kind in KINDS for values in AGREE.values()]
    rig.model.repos[ALPHA].threads = {
        number: Thread(
            kind,
            f"Synthetic {number}",
            texts=COMMENTS,
            fields=dict(record),
            listed=dict(entry),
        )
        for number, (kind, entry, record) in enumerate(cases, start=1)
    }
    names = {external_id(kind, ALPHA, n) for n, (kind, *_) in enumerate(cases, start=1)}
    reads = ItemReads()
    reads.install(rig, monkeypatch)
    await rig.sync()
    assert names <= {ext for method, ext in reads.answered if method == "fetch"}
    assert names <= await rig.live()
    reads.clear()
    for again in (rig.reconcile, rig.reconcile, rig.sync):
        await again()
    assert not names & {ext for method, ext in reads.asked if method == "fetch"}
