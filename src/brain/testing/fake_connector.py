"""A scriptable fake connector with an in-memory backend (spec D7). Synthetic data only.

:class:`FakeBackend` scripts adds, changes, renames, deletions (and re-creation), permission
changes, denied items, failing items, unknown permissions and skipped items, and keeps an event
log. Links use the reserved ``example.invalid`` name; nothing is ever fetched from them.
:class:`FakeConnector` serves it through the contract: the checkpoint is the position in the
log, a change key is the event's sequence number, and a source revision is the SHA-256 of the
content, so one revision never names two contents. :func:`standard_scenario` exercises all of it
and passes ``brain.testing.connector_contract``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    Fetcher,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    MirrorStore,
    PermissionEvidence,
    PermissionUnknown,
    SecretReader,
    Source,
)
from brain.core.fetch_client import no_network
from brain.core.git_mirror import no_mirrors
from brain.core.secret_refs import no_secrets

FAKE_TYPE = "fake"
FAKE_NAMESPACE = "fake"


def revision_of(content: bytes) -> str:
    return "sha256-" + hashlib.sha256(content).hexdigest()


@dataclass
class FakeItem:
    path: str
    content: bytes
    principals: tuple[str, ...]
    collection: str | None
    deleted: bool = False


Kind = Literal["added", "changed", "renamed", "deleted"]


@dataclass(frozen=True)
class FakeEvent:
    seq: int
    kind: Kind
    external_id: str
    path: str
    revision: str | None
    collection: str | None


class FakeBackend:
    """An in-memory source. Principals are given explicitly on every add: there is no default."""

    def __init__(self) -> None:
        self.items: dict[str, FakeItem] = {}
        self.events: list[FakeEvent] = []
        self.collections: dict[str, str] = {}
        self.denied: set[str] = set()
        self.failing: set[str] = set()
        self.unknown: set[str] = set()
        self.skipped: dict[str, str] = {}

    def _log(self, kind: Kind, external_id: str, item: FakeItem) -> None:
        revision = None if kind == "deleted" else revision_of(item.content)
        seq = len(self.events) + 1
        self.events.append(FakeEvent(seq, kind, external_id, item.path, revision, item.collection))

    def _live(self, external_id: str) -> FakeItem:
        item = self.items.get(external_id)
        if item is None or item.deleted:
            raise KeyError("no live item with this id in the fake backend")
        return item

    def collection(self, external_id: str, name: str) -> None:
        self.collections[external_id] = name

    def add(
        self,
        external_id: str,
        path: str,
        content: bytes,
        *,
        principals: Sequence[str],
        collection: str | None = None,
    ) -> None:
        """Add an item, or re-create a deleted one (reported as ``added``)."""
        known = self.items.get(external_id)
        if known is not None and not known.deleted:
            raise ValueError("the item exists; use change")
        item = FakeItem(path, content, tuple(principals), collection)
        self.items[external_id] = item
        self._log("added", external_id, item)

    def change(self, external_id: str, content: bytes) -> None:
        item = self._live(external_id)
        item.content = content
        self._log("changed", external_id, item)

    def rename(self, external_id: str, path: str) -> None:
        item = self._live(external_id)
        item.path = path
        self._log("renamed", external_id, item)

    def delete(self, external_id: str) -> None:
        item = self._live(external_id)
        item.deleted = True
        self._log("deleted", external_id, item)

    def set_permissions(self, external_id: str, principals: Sequence[str]) -> None:
        """A permission change: no change event, read through ``permissions``."""
        self._live(external_id).principals = tuple(principals)


class FakeConnector:
    """Serves a :class:`FakeBackend`. Holds no state of its own besides its configuration."""

    def __init__(
        self,
        backend: FakeBackend,
        *,
        connector_type: str = FAKE_TYPE,
        principal_namespaces: frozenset[str] = frozenset({FAKE_NAMESPACE}),
        page_size: int = 100,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.backend = backend
        self.connector_type = connector_type
        self.principal_namespaces = principal_namespaces
        self.page_size = page_size
        self.clock = clock or (lambda: datetime.now(UTC))

    def _check(self, source: Source) -> None:
        if source.connector_type != self.connector_type:
            raise ConnectorError("the source is of another connector type")

    def _readable(self, external_id: str) -> FakeItem:
        item = self.backend.items.get(external_id)
        if item is None or item.deleted:
            raise ItemGone("the item is gone")
        if external_id in self.backend.denied:
            raise ItemDenied("the item is denied")
        return item

    def change_of(self, event: FakeEvent) -> Change:
        key = f"event-{event.seq}"
        return Change(
            event.kind,
            event.external_id,
            key,
            event.path,
            event.revision,
            collection_id=event.collection,
        )

    async def discover(self, source: Source) -> Discovery:
        self._check(source)
        collections = [DiscoveredCollection(k, v) for k, v in self.backend.collections.items()]
        items = []
        for external_id, item in self.backend.items.items():
            if item.deleted:
                continue
            reason = self.backend.skipped.get(external_id)
            ref = ItemRef(external_id, item.path, revision_of(item.content))
            if reason:
                items.append(DiscoveredItem(ref, item.collection, "skipped", reason))
            else:
                items.append(DiscoveredItem(ref, item.collection, "available"))
        return Discovery(collections, items)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._check(source)
        start = 0 if checkpoint is None else self.position(checkpoint)
        page = self.backend.events[start : start + self.page_size]
        end = start + len(page)
        return ChangeBatch(
            [self.change_of(event) for event in page],
            Checkpoint(str(end)),
            end >= len(self.backend.events),
        )

    def position(self, checkpoint: Checkpoint) -> int:
        value = checkpoint.value
        if not value.isascii() or not value.isdigit() or int(value) > len(self.backend.events):
            raise ConnectorError("invalid checkpoint")
        return int(value)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        self._check(source)
        external_id = item_ref.external_id
        item = self._readable(external_id)
        if external_id in self.backend.failing:
            raise ConnectorError("the item could not be fetched")
        if len(item.content) > source.limits.max_item_bytes:
            # What a real connector does when the source reports a size over the limit: raise
            # early, before reading the content (the core raises its own with fixed text).
            raise ItemTooLarge("the item exceeds the size limit")
        revision = revision_of(item.content)
        return FetchedItem(
            ref=ItemRef(external_id, item.path, revision),
            source_revision=revision,
            content=item.content,
            media_type="text/plain",
            title=item.path.rsplit("/", 1)[-1],
            path=item.path,
            canonical_url=f"https://example.invalid/items/{external_id}",
            owner=None,
            fetched_at=self.clock(),
        )

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        self._check(source)
        item = self._readable(item_ref.external_id)
        if item_ref.external_id in self.backend.unknown:
            raise PermissionUnknown("the item's permissions cannot be read")
        return PermissionEvidence(item.principals, self.clock())


def make_source(
    connector_type: str = FAKE_TYPE,
    config: dict[str, object] | None = None,
    secrets: SecretReader | None = None,
    fetcher: Fetcher | None = None,
    *,
    source_id: UUID | None = None,
    mirrors: MirrorStore | None = None,
) -> Source:
    """A synthetic source for tests; it holds no secret unless ``secrets`` is given, reaches no
    network unless ``fetcher`` is given (for example ``brain.testing.fake_fetch.replay_fetcher``)
    and has no Git mirrors unless ``mirrors`` is given (``brain.testing.fake_git.local_mirrors``).
    Without ``source_id`` it takes the id the fetcher or the store was built for."""
    chosen = (
        source_id
        or (fetcher.source_id if fetcher is not None else None)
        or (mirrors.source_id if mirrors is not None else None)
        or uuid4()
    )
    return Source(
        chosen,
        connector_type,
        config or {},
        secrets or no_secrets(),
        fetcher=fetcher or no_network(),
        mirrors=mirrors or no_mirrors(),
    )
