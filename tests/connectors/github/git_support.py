"""Helpers of the M05-4 tests: synthetic Git repositories served by the real mirror store through
its local transport (``brain.testing.fake_git.local_mirrors``), and API replays.

Synthetic data only: repositories built in the test with ``make_repository`` (author
``Synthetic Author``, fixed dates), served at ``https://github.com/synthetic-org/<name>.git`` and
``https://ghes.example.test/synthetic-org/<name>.git``; the API hosts ``api.github.com`` and
``ghes.example.test`` are replayed and never reached (``GHES_API`` with port 8443 is used only
where no request is sent: the fetch layer refuses that port). Every Git-backed test needs
``git`` 2.37 or later (``tests.core.git_support.need_git``): without it it skips locally and
fails with ``CI=true``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.connectors.github import GitHubClient, GitHubConnector
from brain.connectors.github.git_auth import GitCredentialsFactory
from brain.connectors.github.kept_evidence import EVIDENCE_MAX_AGE
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Credential,
    Discovery,
    ItemRef,
    KnownItems,
    Mirror,
    MirrorStore,
    Source,
    SourceLimits,
)
from brain.testing.connector_contract_known import KitView
from brain.testing.fake_fetch import Exchange, ReplayTransport, replay_fetcher
from brain.testing.fake_git import Commit, Content, local_mirrors, make_repository
from tests.connectors.github.app_support import KeyReads
from tests.connectors.github.rest_support import Clock, Reads, ok
from tests.connectors.github.sync_support import (
    API,
    ORG,
    Ticks,
    config,
    no_threads,
    org_exchanges,
    org_object,
    org_url,
    record,
    repo_url,
    repos_url,
)
from tests.core.git_support import need_git

WEB = "https://github.com"
GHES_API = "https://ghes.example.test:8443/api/v3"
GHES_WEB = "https://ghes.example.test:8443"
Snapshot = Mapping[bytes, Content] | Commit


@pytest.fixture
def git() -> None:
    need_git()


def git_url(name: str, web: str = WEB, owner: str = ORG) -> str:
    return f"{web}/{owner}/{name}.git"


def name_of(repository_id: int) -> str:
    return f"synthetic-repo-{repository_id}"


async def repository(path: Path, commits: Sequence[Snapshot], branch: str = "main") -> list[str]:
    """A synthetic bare repository at ``path``; its commit ids in order."""
    return await make_repository(path, list(commits), branch=branch)


def checks(*values: dict[str, Any], api: str = API, times: int = 1) -> list[Exchange]:
    """The post-sync ``GET /repositories/{id}`` of each record."""
    return [ok(repo_url(value["id"], api), value, times=times) for value in values]


def listing(*values: dict[str, Any], api: str = API, times: int = 1) -> list[Exchange]:
    """The organisation check, the listing of ``values`` and one post-sync check each (the
    disabled ones get none) and empty thread listings (M05-8), ``times`` times."""
    found: list[Exchange] = []
    for _ in range(times):
        found += org_exchanges(list(values), api=api)
        found += checks(*(value for value in values if value.get("disabled") is False), api=api)
        found += no_threads(*values, api=api)
    return found


@dataclass
class GitRig:
    transport: ReplayTransport
    source: Source
    connector: GitHubConnector
    ticks: Ticks
    reads: Reads | KeyReads
    clock: Clock
    store: MirrorStore
    root: Path
    remotes: dict[str, Path] = field(default_factory=dict)
    known: KitView = field(default_factory=KitView)  # the source's known items (M05-12)

    def urls(self) -> list[str]:
        return self.transport.urls_asked()

    def later(self) -> None:
        """Past the minute in which a repository's evidence is shared (M05-22)."""
        self.clock.now += EVIDENCE_MAX_AGE + 1

    async def mirror(self, repository_id: int) -> Mirror | None:
        return await self.store.open(f"r{repository_id}")


def git_run(
    tmp_path: Path,
    exchanges: list[Exchange] | ReplayTransport,
    remotes: Mapping[str, Path] | None = None,
    *,
    settings: dict[str, Any] | None = None,
    max_item_bytes: int | None = None,
    reads: Reads | KeyReads | None = None,
    git_credentials: GitCredentialsFactory | None = None,
    connector: Callable[[Callable[[Source], GitHubClient], Ticks], GitHubConnector] | None = None,
    source_id: UUID | None = None,
    **store_settings: Any,
) -> GitRig:
    """A source with a replayed API and the real mirror store over ``remotes``."""
    transport = exchanges if isinstance(exchanges, ReplayTransport) else ReplayTransport(exchanges)
    chosen = source_id or uuid4()
    fetcher = replay_fetcher(transport, source_id=chosen)
    root = tmp_path / f"mirrors-{chosen.hex[:8]}"
    root.mkdir(exist_ok=True)
    served = dict(remotes or {})
    store = local_mirrors(chosen, root, served, **store_settings)
    reads = Reads() if reads is None else reads
    given = config() if settings is None else settings
    limits = SourceLimits() if max_item_bytes is None else SourceLimits(max_item_bytes)
    view = KitView()
    known = KnownItems(chosen, view)
    source = Source(chosen, "github", given, reads.reader(), limits, fetcher, store, known)
    clock = Clock()
    ticks = Ticks(transport=transport)

    def client(built: Source) -> GitHubClient:
        return GitHubClient(built, clock=clock, sleep=clock.sleep)

    if connector is not None:
        built_connector = connector(client, ticks)
    else:
        built_connector = GitHubConnector(
            now=ticks,
            client_factory=client,
            git_credentials=git_credentials,
            monotonic=clock,
        )
    return GitRig(
        transport, source, built_connector, ticks, reads, clock, store, root, served, view
    )


@dataclass
class SyncRecorder:
    """A wrapper around ``MirrorStore.sync`` (monkeypatched on the class in a test) that records
    each call (``require_related`` in :attr:`related`, one entry per call) and can run ``before``
    right before and ``after`` right after a sync."""

    calls: list[tuple[str, str, tuple[str, ...], Credential | None]] = field(default_factory=list)
    related: list[bool] = field(default_factory=list)
    after: Callable[[MirrorStore, str], Awaitable[None]] | None = None
    before: Callable[[MirrorStore, str], Awaitable[None]] | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original = MirrorStore.sync
        recorder = self

        async def sync(
            store: MirrorStore,
            key: str,
            url: str,
            *,
            branches: list[str] | tuple[str, ...],
            credential: Credential | None = None,
            require_related: bool = False,
        ) -> dict[str, str | None]:
            recorder.calls.append((key, url, tuple(branches), credential))
            recorder.related.append(require_related)
            if recorder.before is not None:
                await recorder.before(store, key)
            heads = await original(
                store,
                key,
                url,
                branches=branches,
                credential=credential,
                require_related=require_related,
            )
            if recorder.after is not None:
                await recorder.after(store, key)
            return heads

        monkeypatch.setattr(MirrorStore, "sync", sync)

    def keys(self) -> list[str]:
        return [call[0] for call in self.calls]


def items_of(found: Discovery, repository_id: int) -> dict[str, Any]:
    """The items of ``repository_id`` by external id (its repository item left out)."""
    prefix = f"repo/{repository_id}/"
    return {
        item.ref.external_id: item
        for item in found.items
        if item.ref.external_id.startswith(prefix)
    }


def file_ref(found: Discovery, external_id: str) -> ItemRef:
    (item,) = (item for item in found.items if item.ref.external_id == external_id)
    return item.ref


def git_record(repository_id: int, **extra: Any) -> dict[str, Any]:
    """A repository record that is synced (``disabled`` False, ``default_branch`` ``main``)."""
    return record(repository_id, **extra)


def off(repository_id: int, **extra: Any) -> dict[str, Any]:
    """A disabled repository record: listed and reported, never synced."""
    return record(repository_id, disabled=True, **extra)


def served(*values: dict[str, Any], api: str = API, times: int = 50) -> list[Exchange]:
    """The organisation, the listing of ``values``, the check of each synced record and empty
    thread listings (M05-8), each answered up to ``times`` times (for tests that call the
    connector several times)."""
    found = [
        ok(org_url(api=api), org_object(), times=times),
        ok(repos_url(api=api), list(values), times=times),
    ]
    found += checks(
        *(value for value in values if value.get("disabled") is False), api=api, times=times
    )
    found += no_threads(*values, api=api, times=times)
    return found


async def drain(
    connector: GitHubConnector, source: Source, value: str | None = None
) -> list[ChangeBatch]:
    """Every batch from ``value`` up to and including the first complete one."""
    batches: list[ChangeBatch] = []
    checkpoint = None if value is None else Checkpoint(value)
    while True:
        batch = await connector.changes(source, checkpoint)
        batches.append(batch)
        if batch.complete or len(batches) > 100:
            return batches
        checkpoint = batch.next_checkpoint
