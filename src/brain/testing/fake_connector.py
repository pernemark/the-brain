"""A scriptable fake connector with an in-memory backend (spec D7). Synthetic data only.

:class:`FakeBackend` scripts adds, changes, renames, deletions (and re-creation), permission
changes, denied items, failing items, unknown permissions, skipped items and a rate limit of the
whole source, and keeps an event log. Links use the reserved ``example.invalid`` name; nothing is
ever fetched from them.
:class:`FakeConnector` serves it through the contract: the checkpoint is the position in the
log, a change key is the event's sequence number, and a source revision is the SHA-256 of the
content, so one revision never names two contents. :func:`standard_scenario` exercises all of it
and passes ``brain.testing.connector_contract``.

With ``partial`` (off by default) every discovery and batch says that the pass was partial.

With ``use_known`` (off by default) the connector uses ``source.known`` (M04-15): ``changes``
reports ``deleted`` for a live known item the backend no longer holds (the sweep's finding is
logged, so a replay reports it again), and ``permissions`` of a ref without a path resolves the path
through the view.

:class:`GroupedFakeConnector` also has the optional ``permissions_of`` (``docs/work/M12-72.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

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
    Fetcher,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    KnownItemsUnavailable,
    LocalRoots,
    MirrorStore,
    PermissionEvidence,
    PermissionUnknown,
    RateLimited,
    SecretReader,
    Source,
    no_local_roots,
)
from brain.core.fetch_client import no_network
from brain.core.git_mirror import no_mirrors
from brain.core.secret_refs import no_secrets
from brain.testing.fake_backend import FakeBackend, FakeEvent, FakeItem, revision_of

__all__ = [
    "FAKE_NAMESPACE",
    "FAKE_TYPE",
    "FakeBackend",
    "FakeConnector",
    "FakeEvent",
    "FakeItem",
    "GroupedFakeConnector",
    "make_source",
    "revision_of",
]

FAKE_TYPE = "fake"
FAKE_NAMESPACE = "fake"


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
        use_known: bool = False,
        partial: bool = False,
    ) -> None:
        self.backend = backend
        self.connector_type = connector_type
        self.principal_namespaces = principal_namespaces
        self.page_size = page_size
        self.clock = clock or (lambda: datetime.now(UTC))
        self.use_known = use_known
        self.partial = partial  # reported on every discovery and batch; a test may change it

    def _check(self, source: Source) -> None:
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
        self._check(source)
        if self.use_known and item_ref.path is None:
            await self._check_known_path(source, item_ref.external_id)
        item = self._readable(item_ref.external_id)
        if item_ref.external_id in self.backend.unknown:
            raise PermissionUnknown("the item's permissions cannot be read")
        return PermissionEvidence(item.principals, self.clock())


class GroupedFakeConnector(FakeConnector):
    """The fake with ``permissions_of``: what its own ``permissions`` gives for each item, in the
    order asked, up to a rate limit. A subclass that overrides ``permissions`` changes both."""

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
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


def make_source(
    connector_type: str = FAKE_TYPE,
    config: dict[str, object] | None = None,
    secrets: SecretReader | None = None,
    fetcher: Fetcher | None = None,
    *,
    source_id: UUID | None = None,
    mirrors: MirrorStore | None = None,
    local_roots: LocalRoots | None = None,
) -> Source:
    """A synthetic source for tests; it holds no secret unless ``secrets`` is given, reaches no
    network unless ``fetcher`` is given (for example ``brain.testing.fake_fetch.replay_fetcher``)
    and has no Git mirrors unless ``mirrors`` is given (``brain.testing.fake_git.local_mirrors``)
    and no local root unless ``local_roots`` is given (``brain.testing.local_roots``).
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
        local_roots=local_roots or no_local_roots(),
    )
