"""``GitHubConnector``: repository items of the configured organisations (``docs/work/M05-3.md``
decisions 6 to 10).

One item and one collection per repository, both ``repo/<id>``. Each contract method parses the
settings first (no I/O), then works through one client built for that call only, so the token is
read at most once per call and nothing (record, listing, ETag, evidence) is kept on the instance
between calls. Building the connector does no I/O and reads no secret. No method sends a
conditional request, and the new modules emit no log records (the client's one record per failed
call stays as built). The one exception is a GitHub App installation token (M05-5): the default
``client_factory`` (``client_factory.default_client_factory``) gives each instance its own
``InstallationTokens`` cache, so a valid token is reused across calls instead of minted per call.

- ``discover``: every repository of the inventory, ``available`` or ``skipped`` (``name_unusable``).
- ``changes``: a present-state pass in id order. The checkpoint is ``v1:start`` or
  ``v1:after:<id>``; anything else starts a pass. At most :data:`CHANGES_PER_BATCH` changes, all
  ``added``, keyed ``repo/<id>:<revision>``; ``deleted`` is never reported (reconcile, ``fetch``
  and ``permissions`` observe removals).
- ``fetch``: ``GET /repositories/{id}``; a record of another id, or of an owner that is not a
  configured organisation, and an unusable name are ``ItemGone``; a 403 stays ``ItemDenied``;
  ``ResponseTooLarge`` becomes ``ItemTooLarge`` (here only).
- ``permissions``: :func:`repository_permissions` for ``repo/<id>``; any other id is unknown.

The repository view is untrusted data: no URL in it is followed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.app_credentials import InstallationTokens
from brain.connectors.github.client_factory import default_client_factory
from brain.connectors.github.evidence_reads import repository_permissions
from brain.connectors.github.inventory import Repository, RestApi, inventory
from brain.connectors.github.principal_ids_policy import CONNECTOR_TYPE, NAMESPACE
from brain.connectors.github.rest_errors import ApiError
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings, parse_settings
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    ResponseTooLarge,
    Source,
)

CHANGES_PER_BATCH = 500
START = "v1:start"
AFTER = "v1:after:"
MEDIA_TYPE = "text/plain; charset=utf-8"
GONE = "the GitHub repository is not an item of this source"
TOO_LARGE = "the GitHub repository record is too large"
_AFTER = re.compile(r"v1:after:([1-9][0-9]{0,18})")
ClientFactory = Callable[[Source], RestApi]
Clock = Callable[[], datetime]


def platform_clock() -> datetime:
    return datetime.now(UTC)


def checkpoint_position(checkpoint: Checkpoint | None) -> int:
    """The id after which the pass continues: 0 for ``v1:start``, ``None`` or any other value."""
    if checkpoint is None or type(checkpoint.value) is not str:
        return 0
    found = _AFTER.fullmatch(checkpoint.value)
    return int(found.group(1)) if found is not None else 0


def _described(repository: Repository, settings: SyncSettings) -> repos.Described:
    return repos.describe(repository.record, repository.id, settings.web_origin)


class GitHubConnector:
    """GitHub repositories of the configured organisations (spec section 3)."""

    connector_type = CONNECTOR_TYPE
    principal_namespaces = frozenset({NAMESPACE})

    __slots__ = ("_client_factory", "_now")

    def __init__(
        self, *, now: Clock | None = None, client_factory: ClientFactory | None = None
    ) -> None:
        self._now: Clock = platform_clock if now is None else now
        # Each instance has its own installation token cache (M05-5 decision 2).
        self._client_factory: ClientFactory = (
            default_client_factory(InstallationTokens())
            if client_factory is None
            else client_factory
        )

    def __repr__(self) -> str:
        return "<GitHubConnector>"

    def __str__(self) -> str:
        return self.__repr__()

    async def discover(self, source: Source) -> Discovery:
        settings = parse_settings(source.config)
        found = await inventory(self._client_factory(source), settings)
        collections: list[DiscoveredCollection] = []
        items: list[DiscoveredItem] = []
        for repository in found:
            described = _described(repository, settings)
            collections.append(DiscoveredCollection(described.external_id, described.label))
            if described.usable:
                ref = ItemRef(described.external_id, described.path, described.revision)
                items.append(DiscoveredItem(ref, described.external_id, "available"))
            else:
                ref = ItemRef(described.external_id, described.path)
                items.append(
                    DiscoveredItem(ref, described.external_id, "skipped", repos.NAME_UNUSABLE)
                )
        return Discovery(collections, items)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        settings = parse_settings(source.config)
        after = checkpoint_position(checkpoint)
        found = await inventory(self._client_factory(source), settings)
        usable: list[tuple[int, repos.Described]] = []
        for repository in sorted(found, key=lambda entry: entry.id):
            described = _described(repository, settings)
            if repository.id > after and described.usable:
                usable.append((repository.id, described))
        batch = usable[:CHANGES_PER_BATCH]
        changes = [
            Change(
                kind="added",
                external_id=described.external_id,
                change_key=f"{described.external_id}:{described.revision}",
                path=described.path,
                source_revision=described.revision,
                title=described.label,
                collection_id=described.external_id,
            )
            for _, described in batch
        ]
        if len(usable) > CHANGES_PER_BATCH:
            return ChangeBatch(changes, Checkpoint(f"{AFTER}{batch[-1][0]}"), False)
        return ChangeBatch(changes, Checkpoint(START), True)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        settings = parse_settings(source.config)
        repository_id = repos.parse_external_id(item_ref.external_id)
        if repository_id is None:
            raise ItemGone(GONE)
        client = self._client_factory(source)
        too_large = False
        answer: object = None
        try:
            answer = await client.get_object(("repositories", repository_id))
        except ResponseTooLarge:
            too_large = True
        if too_large:
            raise ItemTooLarge(TOO_LARGE)
        if type(answer) is not ApiObject:
            raise ApiError("status")  # never: no ETag was sent
        record = answer.data
        if type(record) is not dict or not _in_scope(record, repository_id, settings):
            raise ItemGone(GONE)
        described = repos.describe(record, repository_id, settings.web_origin)
        if not described.usable or described.link is None:
            raise ItemGone(GONE)
        content = repos.view(record, described.path, source.limits.max_item_bytes)
        return FetchedItem(
            ref=ItemRef(described.external_id, described.path, described.revision),
            source_revision=described.revision,
            content=content,
            media_type=MEDIA_TYPE,
            title=described.label,
            path=described.path,
            canonical_url=described.link,
            owner=None,
            fetched_at=self._now(),
        )

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        settings = parse_settings(source.config)
        repository_id = repos.parse_external_id(item_ref.external_id)
        if repository_id is None:
            raise fail.unknown(fail.ITEM_ID)
        client = self._client_factory(source)
        return await repository_permissions(client, settings, repository_id, now=self._now)


def _in_scope(record: dict[str, object], repository_id: int, settings: SyncSettings) -> bool:
    """The record is of ``repository_id`` and owned by a configured organisation."""
    record_id = record.get("id")
    owner = record.get("owner")
    if type(record_id) is not int or record_id != repository_id or type(owner) is not dict:
        return False
    return settings.organisation(owner.get("id")) is not None
