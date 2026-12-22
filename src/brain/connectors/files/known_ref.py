"""A ref without a path, looked up in the source's known items (``docs/work/M04-8.md`` decision 5).

Only a ref whose ``external_id`` is one this connector writes is looked up
(``source.known.lookup``). The answer is the live known item's path, or that the known item is
deleted; an unknown id, a malformed one and a view that cannot answer (``KnownItemsUnavailable``
or any other ``ConnectorError``) give neither, so the caller refuses (fail closed). The path is a
claim from the view, never trusted alone: every caller then reads the file only if it still has
the ref's file id at that path (the backend's file-id check).
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.files import scan_calc
from brain.core.connector_api import ConnectorError, InvalidValue, ItemRef, KnownItem, Source


@dataclass(frozen=True)
class Resolved:
    ref: ItemRef | None  # the ref with the live known item's path
    deleted: bool  # the known item is deleted


NOTHING = Resolved(None, False)


async def _lookup(source: Source, external_id: str) -> KnownItem | None:
    found: KnownItem | None = None
    try:
        found = (await source.known.lookup([external_id])).get(external_id)
    except (ConnectorError, InvalidValue):
        found = None
    return found


async def resolve(source: Source, item_ref: ItemRef) -> Resolved:
    """``item_ref`` itself when it has a path; else what the view knows of its id."""
    if item_ref.path is not None:
        return Resolved(item_ref, False)
    if scan_calc.file_id_of(item_ref.external_id) is None:
        return NOTHING
    known = await _lookup(source, item_ref.external_id)
    if known is None:
        return NOTHING
    if known.deleted:
        return Resolved(None, True)
    return Resolved(ItemRef(item_ref.external_id, known.path), False)
