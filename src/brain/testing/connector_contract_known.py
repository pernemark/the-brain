"""The contract kit's view of a source's known items (``docs/work/M04-15.md`` decision 5).

It holds what the changes reported so far would leave in the catalog, with the catalog's kind rules
(``brain.core.catalog.assets``), and answers as the engine's view does; the bounds and the errors
are those of :class:`~brain.core.connector_known.KnownItems` itself. Like the engine's batch commit,
a page's changes are applied only after the page and its replay are both read.

* unknown id, ``deleted``: a tombstone, at the reported path or else the id;
* unknown id, any other kind: a live item;
* live item, ``deleted``: deleted (path and revision kept);
* deleted item, ``added``: live again;
* deleted item, any other kind: nothing changes and the key is not the last key;
* a live item takes the reported path when there is one;
* ``source_revision`` is the last one a non-``deleted`` change reported;
* a key already seen for the id is a replay and changes nothing.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.core.connector_api import Change, KnownItem


class KitView:
    """A :class:`~brain.core.connector_known.KnownReader` over the changes applied to it."""

    def __init__(self) -> None:
        self._items: dict[str, KnownItem] = {}
        self._keys: dict[str, set[str]] = {}

    def apply(self, changes: Sequence[Change]) -> None:
        for change in changes:
            self._apply(change)

    def _apply(self, change: Change) -> None:
        external_id = change.external_id
        keys = self._keys.setdefault(external_id, set())
        if change.change_key in keys:
            return
        keys.add(change.change_key)
        old = self._items.get(external_id)
        deleted = change.kind == "deleted"
        if old is None:
            path = change.path or external_id
        elif old.deleted and change.kind != "added":
            return  # ignored: a stale change of a deleted item
        elif deleted:
            path = old.path  # a deletion changes nothing but the mark
        else:
            path = change.path or old.path
        revision = None if old is None else old.source_revision
        if not deleted and change.source_revision is not None:
            revision = change.source_revision
        self._items[external_id] = KnownItem(
            external_id, path, deleted, revision, change.change_key
        )

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        return {key: self._items[key] for key in external_ids if key in self._items}

    async def live_after(self, after: str | None, limit: int) -> tuple[KnownItem, ...]:
        live = sorted(
            key
            for key, item in self._items.items()
            if not item.deleted and (after is None or key > after)
        )
        return tuple(self._items[key] for key in live[:limit])
