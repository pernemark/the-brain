"""The name beside a refused size, built again (``docs/work/M12-117.md`` decision 3).

``ItemTooLarge.seen`` is a value of the connector, and content: from who sees the name of an item
the core may later decide something. So it is read once, checked by the rules that hold for the same
fields of a ``FetchedItem`` and built again. Anything that does not hold drops it as a whole: the
answer is None, never a part of it and never an error of another kind. Nothing here logs.
"""

from __future__ import annotations

from brain.core import connector_text, guard_exceptions
from brain.core.connector_errors import ItemTooLarge, SeenItem
from brain.core.connector_fields import canonical_url, text
from brain.core.connector_fields import path as relative_path
from brain.core.connector_rebuild_entries import field_values
from brain.core.connector_values import FetchedItem


def _built(error: ItemTooLarge, external_id: str) -> SeenItem | None:
    if type(error) is not ItemTooLarge:  # a subclass says nothing
        return None
    fields = field_values(error.seen, SeenItem)  # exactly a SeenItem, each field read once
    if connector_text.refused(fields, SeenItem) or fields["external_id"] != external_id:
        return None
    text(fields["external_id"], "external_id")
    relative_path(fields["path"])
    text(fields["source_revision"], "source_revision")
    canonical_url(fields["canonical_url"])
    return SeenItem(**fields)  # type: ignore[arg-type]  # every field checked above


def seen(error: ItemTooLarge, external_id: str) -> SeenItem | None:
    """The core's own copy of ``error.seen``, if it names ``external_id`` and every field holds."""
    try:
        return _built(error, external_id)
    except BaseException as raised:
        if guard_exceptions.propagates(raised, guard_exceptions.cancelling()):
            raise
    return None


def of_item(item: FetchedItem) -> SeenItem:
    """The name of an item the core has just built and refuses itself for its size (decision 4)."""
    return SeenItem(
        item.ref.external_id, item.path, item.source_revision, item.title, item.canonical_url
    )
