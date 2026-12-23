"""``fetch`` of one file (``docs/work/M04-6.md`` criteria 11 and 15).

The ref needs a path and an ``external_id`` ``fid:<n>`` without leading zeros; the path is decoded
segment by segment (one the encoder would not produce, or one decoding to a name no listing holds:
``.``, ``..``, or a name with ``/`` or NUL, is refused before any backend call) and the backend
opens exactly the raw names that were listed. Backend errors map to ``ItemTooLarge``
(too large), ``ItemDenied`` (unreadable), "item unavailable" (vanished, moved, swapped, a hard
link, not a regular file) and "read failed" (anything else). ``ItemGone`` is never raised here: a
path that no longer resolves may be a rename the next pass reports (``FileShareConnector.fetch``
raises it only for a ref without a path whose known item is deleted, ``docs/work/M04-8.md``).
``fetched_at`` is the platform's UTC clock after the read, never a time the share reports.
"""

from __future__ import annotations

from datetime import UTC, datetime

from brain.connectors.files import links_policy, media_policy, names_policy, scan_calc, walk
from brain.connectors.files.backend import (
    BackendFailure,
    FileRead,
    ShareBackend,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.errors import ItemUnavailable, ReadFailed, denied, too_large
from brain.core.connector_api import ConnectorError, FetchedItem, ItemRef


def raw_names(item_ref: ItemRef) -> tuple[tuple[str, ...], tuple[str, ...], int] | None:
    """(escaped segments, raw names, file id) of a ref this connector listed, else None."""
    path = item_ref.path
    file_id = scan_calc.file_id_of(item_ref.external_id)
    if type(path) is not str or file_id is None or len(path) > walk.MAX_PATH_CHARS:
        return None
    segments = tuple(path.split("/"))
    if len(segments) > walk.MAX_DEPTH + 1 or names_policy.join(segments) != path:
        return None
    names = tuple(names_policy.decode(segment) for segment in segments)
    if any(name is None or not listable(name) for name in names):
        return None
    return segments, tuple(name for name in names if name is not None), file_id


def listable(name: str) -> bool:
    """Whether a decoded name could be one a directory listed: never ``.`` or ``..`` and never
    holding ``/`` or NUL. The escape round-trips such names, so they are refused here, before any
    backend call, as well as by the backend itself."""
    return name not in (".", "..") and "/" not in name and "\x00" not in name


async def _read(
    backend: ShareBackend, names: tuple[str, ...], file_id: int, limit: int
) -> FileRead:
    failure: ConnectorError
    try:
        return await backend.read_file(names, file_id, limit)
    except TooLarge:
        failure = too_large()
    except Unreadable:
        failure = denied()
    except Vanished:
        failure = ItemUnavailable()
    except BackendFailure:
        failure = ReadFailed()
    raise failure


async def fetch(
    backend: ShareBackend, config: ShareConfig, max_bytes: int, item_ref: ItemRef
) -> FetchedItem:
    parsed = raw_names(item_ref)
    if parsed is None:
        raise ItemUnavailable
    segments, names, file_id = parsed
    url = links_policy.link(config.base_url, segments)
    if url is None:
        raise ItemUnavailable
    read = await _read(backend, names, file_id, max_bytes)
    fetched_at = datetime.now(UTC)
    return FetchedItem(
        ref=item_ref,
        source_revision=scan_calc.sha256_revision(read.content),
        content=read.content,
        media_type=media_policy.media_type(names[-1]),
        title=names_policy.title(names[-1]),
        path="/".join(segments),
        canonical_url=url,
        owner=None,
        fetched_at=fetched_at,
    )
