"""A scriptable fake connector with an in-memory backend (spec D7). Synthetic data only.

:class:`FakeBackend` scripts adds, changes, renames, deletions (and re-creation), permission
changes, denied items, failing items, unknown permissions, skipped items and a rate limit of the
whole source, and keeps an event log. Links use the reserved ``example.invalid`` name; nothing is
ever fetched from them.
:class:`FakeConnector` serves it through the contract: the checkpoint is the position in the
log, a change key is the event's sequence number, and a source revision is the SHA-256 of the
content, so one revision never names two contents. :func:`standard_scenario` exercises all of it
and passes ``brain.testing.connector_contract``.

It has the optional ``still_gives`` (``docs/work/M12-99.md``), answered from the backend by
content and path; :class:`FakeConnectorWithoutStillGives` is the variant without it, asked with
``fetch``.

``fetch`` says beside ``ItemTooLarge`` under which name it read the item (M12-117). ``tell``
changes what it says, for a test of the kit: it gets that value and the ref asked for, and gives
the value to say, or None to say nothing.

A source whose configuration holds the key ``refused`` is refused by every call with
``SettingsRefused`` naming that key (M12-124).

With ``partial`` (off by default) every discovery and batch says that the pass was partial.

With ``backend.lists_links`` (off by default) every listed item has the link its ``fetch`` gives
(M12-106).
Every batch and listing names ``backend.histories``.

With ``use_known`` (off by default) the connector uses ``source.known`` (M04-15): ``changes``
reports ``deleted`` for a live known item the backend no longer holds (the sweep's finding is
logged, so a replay reports it again), and ``permissions`` of a ref without a path resolves the path
through the view.

:class:`GroupedFakeConnector` also has the optional ``permissions_of`` (``docs/work/M12-72.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from brain.core.connector_api import (
    MAX_KNOWN_PAGE,
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    EvidenceAnswer,
    EvidenceBatch,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    KnownItemsUnavailable,
    PermissionEvidence,
    PermissionSettingsRefused,
    PermissionUnknown,
    RateLimited,
    SeenItem,
    SettingsRefused,
    Source,
)
from brain.testing.fake_backend import FakeBackend, FakeEvent, FakeItem, revision_of
from brain.testing.fake_source import FAKE_TYPE, make_source

__all__ = [
    "FAKE_NAMESPACE",
    "FAKE_TYPE",
    "FakeBackend",
    "FakeConnector",
    "FakeConnectorWithoutStillGives",
    "FakeEvent",
    "FakeItem",
    "GroupedFakeConnector",
    "make_source",
    "revision_of",
]

FAKE_NAMESPACE = "fake"
REFUSED = "the fake's settings are refused"


class FakeConnectorWithoutStillGives:
    """Serves a :class:`FakeBackend`. Holds no state of its own besides its configuration."""

    def __init__(
        self,
        backend: FakeBackend,
        *,
        connector_type: str = FAKE_TYPE,
        principal_namespaces: frozenset[str] = frozenset({FAKE_NAMESPACE}),
        page_size: int = 100,
        clock: Callable[[], datetime] | None = None,
        use_known: bool = False,
        partial: bool = False,
        tell: Callable[[SeenItem, ItemRef], SeenItem | None] | None = None,
    ) -> None:
        self.backend = backend
        self.connector_type = connector_type
        self.principal_namespaces = principal_namespaces
        self.page_size = page_size
        self.clock = clock or (lambda: datetime.now(UTC))
        self.use_known = use_known
        self.partial = partial  # reported on every discovery and batch; a test may change it
        self.tell = tell

    def _check_settings(self, source: Source) -> None:
        if "refused" in source.config:
            raise SettingsRefused(REFUSED, "refused")

    def _check(self, source: Source) -> None:
        self._check_settings(source)
        if source.connector_type != self.connector_type:
            raise ConnectorError("the source is of another connector type")
        if self.backend.limited:  # the first thing any of the four calls meets
            raise RateLimited(self.backend.retry_after)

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
            title=event.title,
            collection_id=event.collection,
        )

    async def discover(self, source: Source) -> Discovery:
        self._check(source)
        collections = [
            DiscoveredCollection(k, v, history=self.backend.histories.get(k))
            for k, v in self.backend.collections.items()
        ]
        items = []
        for external_id, item in self.backend.items.items():
            if item.deleted:
                continue
            reason = self.backend.skipped.get(external_id)
            ref = ItemRef(external_id, item.path, item.revision)
            link = self.backend.link_of(external_id) if self.backend.lists_links else None
            status: Literal["available", "skipped"] = "skipped" if reason else "available"
            items.append(
                DiscoveredItem(ref, item.collection, status, reason or None, canonical_url=link)
            )
        return Discovery(collections, items, partial=self.partial)

    async def sweep(self, source: Source) -> None:
        """Log ``deleted`` for every live known item the backend no longer holds. A view that
        cannot answer is no knowledge: nothing is logged."""
        gone: list[tuple[str, str]] = []
        after: str | None = None
        try:
            while page := await source.known.live_after(after, MAX_KNOWN_PAGE):
                gone += [(i.external_id, i.path) for i in page]
                after = page[-1].external_id
        except KnownItemsUnavailable:
            return
        for external_id, path in gone:
            if external_id not in self.backend.items:
                self.backend.log_removed(external_id, path)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._check(source)
        if self.use_known:
            await self.sweep(source)
        start = 0 if checkpoint is None else self.position(checkpoint)
        page = self.backend.events[start : start + self.page_size]
        end = start + len(page)
        return ChangeBatch(
            [self.change_of(event) for event in page],
            Checkpoint(str(end)),
            end >= len(self.backend.events),
            partial=self.partial,
            histories=list(self.backend.histories.items()),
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
        revision = item.revision
        title = item.path.rsplit("/", 1)[-1] if item.title is None else item.title
        if len(item.content) > source.limits.max_item_bytes:
            # What a real connector does when the source reports a size over the limit: raise
            # early, before reading the content (the core raises its own with fixed text).
            link = self.backend.link_of(external_id)
            name: SeenItem | None = SeenItem(external_id, item.path, revision, title, link)
            if self.tell is not None and name is not None:
                name = self.tell(name, item_ref)
            raise ItemTooLarge("the item exceeds the size limit", seen=name)
        return FetchedItem(
            ref=ItemRef(external_id, item.path, revision),
            source_revision=revision,
            content=item.content,
            media_type="text/plain",
            title=title,
            path=item.path,
            canonical_url=self.backend.link_of(external_id),
            owner=None,
            fetched_at=self.clock(),
        )

    async def _check_known_path(self, source: Source, external_id: str) -> None:
        """Raise ``PermissionUnknown`` unless the view holds ``external_id`` live at the path the
        backend has it: a path from the view is checked against the item."""
        try:
            found = (await source.known.lookup([external_id])).get(external_id)
        except KnownItemsUnavailable:
            found = None
        item = self.backend.items.get(external_id)
        if found is None or found.deleted or item is None or item.path != found.path:
            raise PermissionUnknown("the item's path is not known")

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if "refused" in source.config:
            raise PermissionSettingsRefused(REFUSED, "refused")
        self._check(source)
        if self.use_known and item_ref.path is None:
            await self._check_known_path(source, item_ref.external_id)
        item = self._readable(item_ref.external_id)
        if item_ref.external_id in self.backend.unknown:
            raise PermissionUnknown("the item's permissions cannot be read")
        return PermissionEvidence(
            item.principals, self.clock(), at_one_moment=self.backend.at_one_moment
        )


class FakeConnector(FakeConnectorWithoutStillGives):
    """The fake with ``still_gives``: a ref is given if the backend holds its id live, readable by
    the platform, at its path and with the content of its revision."""

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        self._check(source)
        return frozenset(ref.external_id for ref in refs if self._gives(ref))

    def _gives(self, ref: ItemRef) -> bool:
        item = self.backend.items.get(ref.external_id)
        if item is None or item.deleted or ref.external_id in self.backend.denied:
            return False
        return item.path == ref.path and item.revision == ref.source_revision


class GroupedFakeConnector(FakeConnector):
    """The fake with ``permissions_of``: what its own ``permissions`` gives for each item, in the
    order asked, up to a rate limit. A subclass that overrides ``permissions`` changes both."""

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        if "refused" in source.config:
            raise PermissionSettingsRefused(REFUSED, "refused")
        answers: list[EvidenceAnswer] = []
        for ref in refs:
            try:
                evidence = await self.permissions(source, ref)
            except RateLimited as limit:
                if not answers:
                    raise
                return EvidenceBatch(answers, limit)
            except PermissionUnknown:
                answers.append(EvidenceAnswer(ref.external_id, outcome="unknown"))
            except ItemGone:
                answers.append(EvidenceAnswer(ref.external_id, outcome="gone"))
            except ConnectorError:
                answers.append(EvidenceAnswer(ref.external_id, outcome="failed"))
            else:
                answers.append(EvidenceAnswer(ref.external_id, evidence))
        return EvidenceBatch(answers)
