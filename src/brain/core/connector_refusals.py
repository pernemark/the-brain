"""What ``CheckedConnector.changes`` and ``discover`` return: valid entries and refused ones.

An entry whose text the one predicate refuses (``brain.core.connector_text``) is not handed on, and
it does not refuse the whole batch or discovery: one bad title must not stop a source's deletions
and revocations (``docs/work/M02-15.md`` criterion 4). The guard returns it as a refused entry,
which carries only what passed: the change kind, the identity fields that passed both the
predicate and the value constructor's own rule for that field (a non-blank id, key, revision or
collection id; a path every path rule accepts), the names of the refused fields, and, for a
refused ``change_key``, the replacement key the core derived
(:func:`brain.core.text_policy.replacement_key`). Never a refused value.

These types are the core's only: ``brain.core.connector_api`` does not export them, connectors may
import nothing else of the core (ADR 0003 rule 1, ``tests/test_architecture.py``), and the guard
accepts only exact contract types in what a connector returns, so a connector can neither build
one nor slip one into a result.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.core.connector_values import (
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
)


@dataclass(frozen=True)
class RefusedChange:
    """A change the guard refused. ``external_id`` is None when it was refused: nothing is then
    written for it. ``key`` is the key the change is written under."""

    kind: str
    external_id: str | None
    change_key: str | None
    replacement_key: str | None
    path: str | None
    source_revision: str | None
    collection_id: str | None
    refused: tuple[str, ...]

    @property
    def key(self) -> str | None:
        return self.change_key if self.change_key is not None else self.replacement_key


@dataclass(frozen=True)
class RefusedItem:
    """A discovered item the guard refused (its ``external_id`` None when that was refused)."""

    external_id: str | None
    path: str | None
    source_revision: str | None
    collection_id: str | None
    refused: tuple[str, ...]


@dataclass(frozen=True)
class RefusedCollection:
    """A discovered collection the guard refused: it is not written."""

    external_id: str | None
    refused: tuple[str, ...]


@dataclass(frozen=True)
class CheckedBatch:
    """``batch`` holds the valid changes (built by ``ChangeBatch``); ``entries`` holds every entry
    of the connector's batch in its order, each a valid ``Change`` or a ``RefusedChange``."""

    batch: ChangeBatch
    entries: tuple[Change | RefusedChange, ...]

    @property
    def changes(self) -> tuple[Change, ...]:
        return tuple(self.batch.changes)

    @property
    def histories(self) -> dict[str, str]:
        return dict(self.batch.histories)

    @property
    def next_checkpoint(self) -> Checkpoint:
        return self.batch.next_checkpoint

    @property
    def complete(self) -> bool:
        return self.batch.complete

    @property
    def partial(self) -> bool:
        return self.batch.partial

    @property
    def refused(self) -> tuple[RefusedChange, ...]:
        return tuple(entry for entry in self.entries if type(entry) is RefusedChange)

    def refused_fields(self) -> tuple[str, ...]:
        """The names of every refused field, sorted, each once (for a log line)."""
        return tuple(sorted({name for entry in self.refused for name in entry.refused}))


@dataclass(frozen=True)
class CheckedDiscovery:
    """``discovery`` holds the valid collections and items (built by ``Discovery``)."""

    discovery: Discovery
    refused_items: tuple[RefusedItem, ...] = ()
    refused_collections: tuple[RefusedCollection, ...] = ()

    @property
    def collections(self) -> tuple[DiscoveredCollection, ...]:
        return tuple(self.discovery.collections)

    @property
    def items(self) -> tuple[DiscoveredItem, ...]:
        return tuple(self.discovery.items)

    @property
    def partial(self) -> bool:
        return self.discovery.partial

    def refused_fields(self) -> tuple[str, ...]:
        """The names of every refused field, sorted, each once (for a log line)."""
        names = {name for entry in self.refused_items for name in entry.refused}
        names.update(name for entry in self.refused_collections for name in entry.refused)
        return tuple(sorted(names))
