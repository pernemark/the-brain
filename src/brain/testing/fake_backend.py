"""The fake connector's in-memory backend (spec D7). Synthetic data only.

:class:`FakeBackend` scripts adds, changes, renames, deletions (and re-creation), permission
changes, denied items, failing items, unknown permissions and skipped items, and keeps an event
log. ``at_one_moment`` is what its evidence says. While ``limited`` is set, every connector call
meets a rate limit with ``retry_after``.
:meth:`FakeBackend.remove` takes an item away with no event, so only a sweep of the known items
finds it (M04-15). ``brain.testing.fake_connector`` serves it through the contract and re-exports
these names.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal


def revision_of(content: bytes) -> str:
    return "sha256-" + hashlib.sha256(content).hexdigest()


@dataclass
class FakeItem:
    path: str
    content: bytes
    principals: tuple[str, ...]
    collection: str | None
    deleted: bool = False
    title: str | None = None  # a title of its own; None: the last segment of the path

    @property
    def revision(self) -> str:
        """Of the content, and of the title where the item has one of its own: path and revision
        settle the title (M12-117)."""
        if self.title is None:
            return revision_of(self.content)
        return revision_of(self.content + b"\x00" + self.title.encode())


Kind = Literal["added", "changed", "renamed", "deleted"]


@dataclass(frozen=True)
class FakeEvent:
    seq: int
    kind: Kind
    external_id: str
    path: str
    revision: str | None
    collection: str | None
    title: str | None = None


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
        self.limited = False  # a limit of the whole source: every connector call meets it
        self.retry_after: int | None = None
        self.at_one_moment = False  # what its evidence says (``PermissionEvidence``)
        self.links: dict[str, str] = {}  # the link of an item, where it is not the usual one
        self.lists_links = False  # ``discover`` gives each item's link (M12-106)
        self.histories: dict[str, str] = {}  # the history of a collection's links, if it has one

    def link_of(self, external_id: str) -> str:
        return self.links.get(external_id, f"https://example.invalid/items/{external_id}")

    def _log(self, kind: Kind, external_id: str, item: FakeItem) -> None:
        revision = None if kind == "deleted" else item.revision
        seq = len(self.events) + 1
        event = FakeEvent(
            seq, kind, external_id, item.path, revision, item.collection, title=item.title
        )
        self.events.append(event)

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

    def retitle(self, external_id: str, title: str) -> None:
        """The title alone changes: the path and the content stay."""
        item = self._live(external_id)
        item.title = title
        self._log("changed", external_id, item)

    def rename(self, external_id: str, path: str) -> None:
        item = self._live(external_id)
        item.path = path
        self._log("renamed", external_id, item)

    def delete(self, external_id: str) -> None:
        item = self._live(external_id)
        item.deleted = True
        self._log("deleted", external_id, item)

    def remove(self, external_id: str) -> None:
        """An item vanishes with no event: only a sweep of the known items can find it."""
        self._live(external_id)
        del self.items[external_id]

    def log_removed(self, external_id: str, path: str) -> None:
        """Log the deletion a sweep found, once."""
        last = next((e for e in reversed(self.events) if e.external_id == external_id), None)
        if last is not None and last.kind == "deleted":
            return
        seq = len(self.events) + 1
        self.events.append(FakeEvent(seq, "deleted", external_id, path, None, None))

    def limit(self, retry_after: int | None = None) -> None:
        self.limited, self.retry_after = True, retry_after

    def unlimit(self) -> None:
        self.limited = False

    def set_permissions(self, external_id: str, principals: Sequence[str]) -> None:
        """A permission change: no change event, read through ``permissions``."""
        self._live(external_id).principals = tuple(principals)
