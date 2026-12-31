"""One entry of a connector's batch or listing, read once and built again
(used by ``brain.core.connector_rebuild``, which says why).

:func:`field_values` reads an instance's fields once, by the field list of its class. What follows
works on what was read, never on the instance: the text predicate, the rules of the refused entry
(``brain.core.connector_refusals``) and the constructor. So a value altered after it was read gains
its connector nothing.

What these functions raise may hold a value of the connector: they run inside the guard of
``brain.core.connector_rebuild`` only, which answers with fixed text.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

from brain.core import connector_text
from brain.core.connector_errors import InvalidValue
from brain.core.connector_fields import canonical_url, one_of
from brain.core.connector_fields import path as relative_path
from brain.core.connector_refusals import RefusedChange, RefusedCollection, RefusedItem
from brain.core.connector_values import (
    CHANGE_KINDS,
    DISCOVERY_STATUSES,
    Change,
    DiscoveredCollection,
    DiscoveredItem,
    ItemRef,
)
from brain.core.text_policy import replacement_key


def field_values(value: object, cls: type[DataclassInstance]) -> dict[str, object]:
    """The init fields of ``dataclasses.fields(cls)``, read from ``value``'s own ``__dict__``.

    ``value`` must be exactly ``cls``. The field list is the class's, never the instance's; a field
    the instance does not hold is :class:`InvalidValue`, not the class default.
    """
    if type(value) is not cls:
        raise InvalidValue("a value is not of its contract type")
    own = object.__getattribute__(value, "__dict__")
    if type(own) is not dict:
        raise InvalidValue("a value has no plain field mapping")
    found: dict[str, object] = {}
    for spec in dataclasses.fields(cls):  # the class's own field list, never the instance's
        if not spec.init:
            continue  # computed by the constructor (FetchedItem.content_hash), never copied
        if spec.name not in own:
            raise InvalidValue("a value is missing a field")
        found[spec.name] = own[spec.name]
    return found


def kept(fields: dict[str, object], name: str, refused: list[str]) -> str | None:
    """The field if it passed the predicate and is not blank, else None (listed as refused)."""
    value = fields[name]
    if value is None or name in refused:
        return None
    if type(value) is not str or not value.strip():
        refused.append(name)
        return None
    return value


def kept_path(fields: dict[str, object], refused: list[str]) -> str | None:
    """The path if it passed the predicate and every path rule, else None."""
    value = kept(fields, "path", refused)
    if value is None:
        return None
    try:
        return relative_path(value)
    except InvalidValue:
        refused.append("path")
        return None


def change_entry(value: object, position: int, checkpoint: str) -> Change | RefusedChange:
    """A new ``Change``, or the refused entry if a text field fails the predicate."""
    fields = field_values(value, Change)
    kind = one_of(fields["kind"], CHANGE_KINDS, "change kind")
    refused = list(connector_text.refused(fields, Change))
    if not refused:
        return Change(**fields)  # type: ignore[arg-type]  # every field checked by Change
    external_id = kept(fields, "external_id", refused)
    change_key = kept(fields, "change_key", refused)
    replacement = None
    if change_key is None:
        replacement = replacement_key(kind, fields["change_key"], checkpoint, position)
    return RefusedChange(
        kind,
        external_id,
        change_key,
        replacement,
        kept_path(fields, refused),
        kept(fields, "source_revision", refused),
        kept(fields, "collection_id", refused),
        tuple(sorted(set(refused))),
    )


def collection_entry(value: object) -> DiscoveredCollection | RefusedCollection:
    fields = field_values(value, DiscoveredCollection)
    refused = list(connector_text.refused(fields, DiscoveredCollection))
    if not refused:
        return DiscoveredCollection(**fields)  # type: ignore[arg-type]  # checked there
    external_id = kept(fields, "external_id", refused)
    return RefusedCollection(external_id, tuple(sorted(set(refused))))


def item_entry(
    value: object, known: frozenset[str], refused_ids: frozenset[str]
) -> DiscoveredItem | RefusedItem:
    """A new item, or the refused entry if a text field (its ref's included) fails the predicate
    or it names a refused collection. ``known`` holds the valid collections' ids, ``refused_ids``
    those of the refused collections whose id passed; a collection in neither is refused whole,
    as the ``Discovery`` constructor does."""
    fields = field_values(value, DiscoveredItem)
    ref = field_values(fields["ref"], ItemRef)
    one_of(fields["status"], DISCOVERY_STATUSES, "discovery status")
    refused = [
        *connector_text.refused(ref, ItemRef),
        *connector_text.refused(fields, DiscoveredItem),
    ]
    collection = fields["collection_id"]
    if "collection_id" not in refused and collection is not None and collection not in known:
        if collection not in refused_ids:  # exactly str: it passed the predicate
            raise InvalidValue("an item names a collection that was not discovered")
        refused.append("collection_id")  # a refused collection: the item gets none
    link = fields["canonical_url"]
    if "canonical_url" not in refused and link is not None:
        try:
            canonical_url(link)
        except InvalidValue:
            refused.append("canonical_url")
    if not refused:
        rest = {name: value for name, value in fields.items() if name != "ref"}
        return DiscoveredItem(ItemRef(**ref), **rest)  # type: ignore[arg-type]  # checked there
    return RefusedItem(
        kept(ref, "external_id", refused),
        kept_path(ref, refused),
        kept(ref, "source_revision", refused),
        kept(fields, "collection_id", refused),
        tuple(sorted(set(refused))),
    )
