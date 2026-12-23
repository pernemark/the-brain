"""The inventory kept for one pass, and how a batch uses it (``docs/work/M05-20.md``).

:class:`KeptInventory` is owned by one connector instance and used by ``changes`` only. It holds
the usable repositories of one complete inventory, with the source id and configuration it was
read for and the time just before its first request. It is given back only for an equal source id
and configuration, and only up to :data:`INVENTORY_MAX_AGE` (a monotonic clock). ``connector``
drops it on any exception of ``changes``, cancellation included, and ``changes_pass`` when a batch
completes the pass.

:class:`BatchInventory` is one batch's view. The first batch of a pass, and one that finds nothing
kept, reads the inventory, so its entries are as fresh as they can be. Any other batch uses what is
kept, and then:

- **An entry is confirmed before it is used** (decision 2): :meth:`BatchInventory.confirm` reads
  ``GET /repositories/{id}`` and compares its revision (both digests) and ``has_issues`` with the
  entry's. A difference, a 404, a 410 or a 403 drops what is kept and raises
  :class:`EntryStale`; the caller asks :meth:`BatchInventory.at` again, which reads the inventory.
  Any other error propagates. The record is only compared: what is reported and synced always comes
  from a listing.
- **A repository found gone at its threads** drops what is kept too, and the inventory is read
  again before the next repository: a repository deleted while the listing was read shifts its
  entries, so another one may be missing from it.

A batch reads the inventory at most once, and confirms nothing after it did. No principal, evidence
or ``read_at`` ever comes from here: ``fetch`` and ``permissions()`` neither read nor write it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from brain.connectors.github import repository_policy as repos
from brain.connectors.github.inventory import Repository, RestApi, inventory
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.core.connector_api import ItemDenied, ItemGone, Source

INVENTORY_MAX_AGE = 15 * 60.0  # seconds
Monotonic = Callable[[], float]
Usable = tuple[Repository, ...]


class EntryStale(Exception):
    """A kept entry was not confirmed. It never leaves ``changes_pass``."""


@dataclass(frozen=True, repr=False)
class _Kept:
    source_id: object
    config: Mapping[str, object]
    usable: Usable
    read_at: float

    def __repr__(self) -> str:
        return "<Kept>"


class KeptInventory:
    """What one connector instance keeps between the batches of a pass (module docstring)."""

    __slots__ = ("_kept", "_now")

    def __init__(self, now: Monotonic | None = None) -> None:
        self._now: Monotonic = time.monotonic if now is None else now
        self._kept: _Kept | None = None

    def __repr__(self) -> str:
        return "<KeptInventory>"

    def now(self) -> float:
        return self._now()

    def get(self, source: Source) -> Usable | None:
        """What is kept for ``source``, or None when the inventory has to be read."""
        kept = self._kept
        if kept is None or kept.source_id != source.id or kept.config != source.config:
            return None
        if self._now() - kept.read_at > INVENTORY_MAX_AGE:
            return None
        return kept.usable

    def keep(self, source: Source, usable: Usable, read_at: float) -> None:
        self._kept = _Kept(source.id, source.config, usable, read_at)

    def drop(self) -> None:
        self._kept = None


def _id(repository: Repository) -> int:
    return repository.id


def confirms(entry: dict[str, object], record: object) -> bool:
    """``record`` gives the revision and the ``has_issues`` of the listing entry ``entry``."""
    if type(record) is not dict or repos.revision(record) != repos.revision(entry):
        return False
    listed, read = entry.get("has_issues"), record.get("has_issues")
    return type(listed) is type(read) and listed == read


class BatchInventory:
    """The usable repositories one batch goes through, in id order (module docstring)."""

    __slots__ = ("_client", "_index", "_kept", "_read", "_settings", "_source", "_usable")

    def __init__(
        self,
        source: Source,
        client: RestApi,
        settings: SyncSettings,
        kept: KeptInventory,
        *,
        start: bool,
    ) -> None:
        self._source = source
        self._client = client
        self._settings = settings
        self._kept = kept
        self._usable = None if start else kept.get(source)  # None: to be read
        self._index = 0  # of the next one in ``_usable``
        self._read = False  # this batch read it itself

    def __repr__(self) -> str:
        return "<BatchInventory>"

    async def at(self, lowest: int) -> Repository | None:
        """The usable repository with the lowest id from ``lowest`` on, None after the last.
        ``lowest`` never goes down within a batch."""
        if self._usable is None:
            self._usable, self._index = await self._listed(), 0
        usable = self._usable
        while self._index < len(usable) and usable[self._index].id < lowest:
            self._index += 1
        return usable[self._index] if self._index < len(usable) else None

    async def _listed(self) -> Usable:
        read_at = self._kept.now()
        found = await inventory(self._client, self._settings)
        web = self._settings.web_origin
        usable = tuple(
            sorted((r for r in found if repos.describe(r.record, r.id, web).usable), key=_id)
        )
        self._read = True
        self._kept.keep(self._source, usable, read_at)
        return usable

    async def confirm(self, repository: Repository) -> None:
        """Return when ``repository`` may be used as listed, else :class:`EntryStale`."""
        if self._read:
            return
        record: object = None
        try:
            answer = await self._client.get_object(("repositories", repository.id))
            record = answer.data if type(answer) is ApiObject else None
        except (ItemGone, ItemDenied):
            record = None
        if not confirms(repository.record, record):
            self.distrust()
            raise EntryStale()

    def distrust(self) -> None:
        """Drop what is kept; this batch reads the inventory again unless it already did."""
        self._kept.drop()
        if not self._read:
            self._usable = None
