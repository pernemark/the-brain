"""``GitHubConnector``: repository, file, commit, issue and pull request items of the configured
organisations (``docs/work/M05-3.md`` decisions 6 to 10, ``docs/work/M05-4.md``,
``docs/work/M05-8.md``).

One collection per repository, ``repo/<id>``, holding the repository item ``repo/<id>``, the
files of its default branch ``repo/<id>/file/<E(path)>`` (or ``file-sha256``), its most recent
commits ``repo/<id>/commit/<sha>``, when its files are not listed the marker ``repo/<id>/tree``,
and its issues ``repo/<id>/issue/<n>`` and pull requests ``repo/<id>/pull/<n>``. Each contract
method parses the settings first (no I/O), then works through one client built for that call
only, so the token is read at most once per call and nothing
(record, listing, ETag, evidence) is kept on the instance between calls, with three exceptions:

- a GitHub App installation token (M05-5): each instance has one ``InstallationTokens`` cache, used
  by its default ``client_factory`` and its default ``git_credentials`` alike, so a valid token
  is reused across calls and between REST and Git;
- the repository inventory of the current pass (``kept_inventory``, ``docs/work/M05-20.md``), for
  ``changes`` only. ``discover``, ``fetch`` and ``permissions`` neither read nor write it;
- a repository's record and evidence, for ``permissions`` of its other items for at most a minute
  (``kept_evidence``, ``docs/work/M05-22.md``). A ``fetch`` of an item of the repository and
  ``permissions`` of its ``repo`` item drop them before their first request, and ``changes`` and
  ``discover`` drop everything kept: evidence is never older than what was observed since.

Building the connector does no I/O and reads no secret.

- ``discover``: every repository of the inventory; for each usable one, its Git part
  (``git_items.discovered_git``): one checked sync, then its files and commit window, or the
  marker with its reason; then its issues and pull requests (``thread_listings``), unless it is
  disabled. A repository whose own record answers 404 or 410 (``RepositoryGone``,
  ``docs/work/M05-19.md`` decision 3) keeps its collection and has no item, whatever was already
  read for it, and its mirror is removed, so reconcile deletes its items and the next pass after
  its return lists it in full. One whose record is denied (``RepositoryDenied``,
  ``docs/work/M05-23.md`` decision 3) loses its mirror too, and in place of what was read for it
  each live item the catalog holds of it is listed ``skipped`` (``denied_repository.held_items``),
  so reconcile deletes none and gives none evidence; the ``Discovery`` is ``partial``. When every
  usable repository is denied it raises. Any other listing error raises, so nothing is listed.
- ``changes``: one pass for the whole connector in the ``v3`` checkpoint grammar
  (``changes_pass``, ``pass_policy``).
- ``fetch``: by id form (``item_ids_policy``; ``item_fetch``, or ``thread_reads.fetch_thread``
  for a thread).
- ``still_gives``: ``still_reads`` (``docs/work/M05-24.md``); it observes nothing.
- ``permissions``: for a thread, ``thread_reads.thread_permissions`` (bound to its repository
  first); for a ``repo`` id, :func:`repository_permissions`, always read, and only when the ref's
  revision states the access facts of the record read (``docs/work/M05-18.md`` decision 2); for
  every other known form, ``evidence_reads.shared_permissions`` of the repository the id names,
  with the read-only mirror check of ``presence_reads`` for a ``file`` or ``file-sha256`` id
  (``docs/work/M05-13.md`` decision 2);
  any other id is unknown, before any request, and so is any other than a ``repo`` id listed without
  a source revision: it was not read again (``docs/work/M05-23.md`` decision 3).

The repository view and repository content are untrusted data: no URL in them is followed.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from brain.connectors.github import item_ids_policy as item_ids
from brain.connectors.github import repository_policy as repos
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.app_credentials import InstallationTokens
from brain.connectors.github.changes_pass import CHANGES_PER_BATCH, changes_batch
from brain.connectors.github.client_factory import default_client_factory
from brain.connectors.github.denied_repository import held_items, log_denied
from brain.connectors.github.evidence_reads import (
    repository_permissions,
    shared_permissions,
)
from brain.connectors.github.git_auth import (
    GitCredentials,
    GitCredentialsFactory,
    default_git_credentials,
)
from brain.connectors.github.git_items import discovered_git
from brain.connectors.github.git_target_policy import mirror_key, target
from brain.connectors.github.inventory import Repository, RestApi, inventory
from brain.connectors.github.item_fetch import GONE, fetch_item
from brain.connectors.github.kept_evidence import KeptEvidence
from brain.connectors.github.kept_inventory import KeptInventory, Monotonic
from brain.connectors.github.mirror_sync import remove_mirror
from brain.connectors.github.pass_policy import START
from brain.connectors.github.presence_reads import Presence
from brain.connectors.github.principal_ids_policy import CONNECTOR_TYPE, NAMESPACE
from brain.connectors.github.still_reads import still_given
from brain.connectors.github.sync_config_policy import SyncSettings, parse_settings
from brain.connectors.github.sync_errors import (
    ListingUnavailable,
    RepositoryDenied,
    RepositoryGone,
)
from brain.connectors.github.thread_listings import (
    Tally,
    discovered_item,
    repository_threads,
    thread_facts,
)
from brain.connectors.github.thread_policy import ThreadId
from brain.connectors.github.thread_reads import fetch_thread, thread_permissions
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    Source,
)

__all__ = [
    "CHANGES_PER_BATCH",
    "CONNECTOR_TYPE",
    "START",
    "GitHubConnector",
    "factory",
    "platform_clock",
]

ClientFactory = Callable[[Source], RestApi]
Clock = Callable[[], datetime]


def platform_clock() -> datetime:
    return datetime.now(UTC)


class GitHubConnector:
    """GitHub repositories, their default branches' files and commits, their issues and pull
    requests (spec section 3)."""

    connector_type = CONNECTOR_TYPE
    principal_namespaces = frozenset({NAMESPACE})

    __slots__ = ("_client_factory", "_evidence", "_git_credentials", "_inventory", "_now")

    def __init__(
        self,
        *,
        now: Clock | None = None,
        client_factory: ClientFactory | None = None,
        git_credentials: GitCredentialsFactory | None = None,
        monotonic: Monotonic | None = None,
    ) -> None:
        self._now: Clock = platform_clock if now is None else now
        self._inventory = KeptInventory(monotonic)
        self._evidence = KeptEvidence(monotonic)
        # One installation token cache per instance, for REST and Git alike (M05-4 decision 7).
        tokens = InstallationTokens()
        self._client_factory: ClientFactory = (
            default_client_factory(tokens) if client_factory is None else client_factory
        )
        self._git_credentials: GitCredentialsFactory = (
            default_git_credentials(tokens) if git_credentials is None else git_credentials
        )

    def __repr__(self) -> str:
        return "<GitHubConnector>"

    def __str__(self) -> str:
        return self.__repr__()

    async def discover(self, source: Source) -> Discovery:
        with self._evidence.observing(None):
            return await self._discover(source)

    async def _discover(self, source: Source) -> Discovery:
        settings = parse_settings(source.config)
        client = self._client_factory(source)
        credentials = self._git_credentials(source, settings)
        found = await inventory(client, settings)
        tally = Tally()
        collections: list[DiscoveredCollection] = []
        items: list[DiscoveredItem] = []
        usable = 0
        denied: list[int] = []
        for repository in found:
            described = repos.describe(repository.record, repository.id, settings.web_origin)
            collections.append(DiscoveredCollection(described.external_id, described.label))
            usable += described.usable
            try:
                items += await _discovered(source, client, settings, credentials, repository, tally)
                continue
            except RepositoryGone:
                pass
            except RepositoryDenied:
                denied.append(repository.id)
            await remove_mirror(source.mirrors, mirror_key(repository.id))
        if denied:
            log_denied(source, len(denied))
            if len(denied) == usable:  # the credential lost its access: nothing was observed
                raise ListingUnavailable()
        for repository_id in denied:
            items += await held_items(source.known, repository_id)
        return Discovery(collections, items, partial=bool(denied))

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        try:
            settings = parse_settings(source.config)
            client = self._client_factory(source)
            credentials = self._git_credentials(source, settings)
            with self._evidence.observing(None):
                return await changes_batch(
                    source, client, settings, credentials, checkpoint, self._inventory
                )
        except BaseException:  # cancellation included: a failed pass starts from a new inventory
            self._inventory.drop()
            raise

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        settings = parse_settings(source.config)
        item = item_ids.parse(item_ref.external_id)
        if item is None:
            raise ItemGone(GONE)
        client = self._client_factory(source)
        thread = _thread(item)
        with self._evidence.observing(item.repository_id):
            if thread is not None:
                return await fetch_thread(source, client, settings, thread, self._now)
            return await fetch_item(source, client, settings, item, item_ref, self._now)

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        settings = parse_settings(source.config)
        client = self._client_factory(source)
        return await still_given(self._evidence, source.mirrors, client, settings, refs)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        settings = parse_settings(source.config)
        item = item_ids.parse(item_ref.external_id)
        if item is None:
            raise fail.unknown(fail.ITEM_ID)
        if item_ref.source_revision is None and item.form != "repo":
            raise fail.unknown(fail.NO_REVISION)
        client = self._client_factory(source)
        thread = _thread(item)
        if thread is not None:
            return await thread_permissions(
                self._evidence, source, client, settings, thread, now=self._now
            )
        if item.form == "repo":  # its revision must state the facts of the record read with it
            with self._evidence.observing(item.repository_id):
                return await repository_permissions(
                    client, settings, item.repository_id, now=self._now, listed=item_ref
                )
        presence: Presence | None = None
        if item.form == "file" or item.form == "digest":
            presence = Presence(source.mirrors, item, item_ref.external_id)
        return await shared_permissions(
            self._evidence,
            source,
            client,
            settings,
            item.repository_id,
            now=self._now,
            presence=presence,
        )


def factory() -> GitHubConnector:
    """The registered factory (``brain.worker.connectors``): default wiring, no I/O, no secret."""
    return GitHubConnector()


async def _discovered(
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    credentials: GitCredentials,
    repository: Repository,
    tally: Tally,
) -> list[DiscoveredItem]:
    """Every item of ``repository``: all of them, or an error and none."""
    web = settings.web_origin
    described = repos.describe(repository.record, repository.id, web)
    if described.usable:
        ref = ItemRef(described.external_id, described.path, described.revision)
        items = [DiscoveredItem(ref, described.external_id, "available")]
    else:
        ref = ItemRef(described.external_id, described.path)
        items = [DiscoveredItem(ref, described.external_id, "skipped", repos.NAME_UNUSABLE)]
    git = target(repository.record, repository.id, web)
    items += await discovered_git(source, client, repository, git, credentials, settings)
    if described.usable:
        listed = await repository_threads(client, settings, repository)
        tally.add(len(listed))
        items += [discovered_item(thread_facts(described.path, web, t)) for t in listed]
    return items


def _thread(item: item_ids.ItemId) -> ThreadId | None:
    """The thread of an ``issue`` or ``pull`` id, else None."""
    if item.form == "issue" or item.form == "pull":
        return ThreadId(item.form, item.repository_id, item.number)
    return None
