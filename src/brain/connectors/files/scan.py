"""Reading a listed file for its revision (``docs/work/M04-6.md`` decision 5, criteria 8 and 9).

A file read in full within ``max_item_bytes`` has the ``sha256:`` revision of exactly those bytes;
a file over the limit (by its listed size, or found so while reading) or one the platform may not
read has the ``meta:`` marker. A file that vanishes or changes while it is read is None: it is left
out of this listing and reported again by the next pass (its ``ctime`` then is at or after the next
``since``). Any other backend error fails the whole call (decision 9).

The callers read in groups (``groups``, ``docs/work/M12-71.md``): what :func:`assess` gives counts
only once its group is confirmed. The content is dropped here; its hash alone leaves.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.files import scan_calc
from brain.connectors.files.backend import (
    BackendFailure,
    FileRead,
    ShareBackend,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.walk import Visit


@dataclass(frozen=True)
class Assessed:
    revision: str
    ctime_ns: int
    hashed: int


async def assess(backend: ShareBackend, visit: Visit, max_bytes: int) -> Assessed | None:
    entry = visit.entry
    marker = Assessed(scan_calc.meta_revision(entry), entry.ctime_ns, 0)
    if entry.size > max_bytes:
        return marker
    read: FileRead | None = None
    failed = False
    try:
        read = await backend.read_file(visit.raw, entry.file_id, max_bytes)
    except (TooLarge, Unreadable):
        return marker
    except Vanished:
        return None
    except BackendFailure:
        failed = True
    if failed or read is None:
        raise ListingFailed
    return Assessed(scan_calc.sha256_revision(read.content), read.entry.ctime_ns, len(read.content))
