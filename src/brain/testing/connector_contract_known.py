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

``evidence_digest`` (``docs/work/M04-27.md`` decision 6) is that of what the connector's own
``permissions`` last answered the kit's item checks for the item (:meth:`KitView.answered`). It is
``None`` before the first answer, after a deletion, and after ``PermissionUnknown``, any other
refusal, or evidence without principals, as the engine then holds evidence that grants nothing.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace

from brain.core.connector_api import Change, KnownItem, evidence_digest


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
        digest = None if deleted or old is None else old.evidence_digest
        self._items[external_id] = KnownItem(
            external_id, path, deleted, revision, change.change_key, digest
        )

    def answered(self, external_id: str, principals: Collection[str]) -> None:
        """``permissions`` of the item gave these principals; none when it gave no evidence."""
        item = self._items.get(external_id)
        if item is None or item.deleted:
            return
        digest = evidence_digest(principals) if principals else None
        self._items[external_id] = replace(item, evidence_digest=digest)

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        return {key: self._items[key] for key in external_ids if key in self._items}

    async def live_after(self, after: str | None, limit: int) -> tuple[KnownItem, ...]:
        live = sorted(
            key
            for key, item in self._items.items()
            if not item.deleted and (after is None or key > after)
        )
        return tuple(self._items[key] for key in live[:limit])
