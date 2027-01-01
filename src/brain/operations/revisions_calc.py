"""Which revisions a removal takes, and what a count says (``docs/work/M12-111.md`` decisions 2
and 3). Pure, no I/O.

A revision is ``fetched``, ``removing`` (removed, its stored bytes not dealt with yet) or
``removed``. The current revision is listed only when it is not fetched. The digest is over the
list that a count shows; a removal compares it before it changes a fetched revision. One that only
finishes what was begun compares nothing: the removed rows say that it was decided.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from brain.core.catalog.revision_removal import Revision

FETCHED: Final = "fetched"
REMOVING: Final = "removing"
REMOVED: Final = "removed"
MOST: Final = 100
"""Revisions in one removal, and in the list of a count."""
MOST_TEXT: Final = 100
"""Characters of a source revision that a count shows."""

CURRENT: Final = "current_revision"
UNKNOWN_REVISION: Final = "unknown_revision"
TOO_MANY: Final = "too_many"
CHANGED: Final = "changed"


class Refused(Exception):
    """Nothing was changed. ``code`` is a fixed text; ``until``: from when it can be done."""

    def __init__(self, code: str, until: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.until = until


def state_of(revision: Revision) -> str:
    if revision.status == FETCHED:
        return FETCHED
    return REMOVED if revision.content_hash is None else REMOVING


def listed(revisions: Sequence[Revision], current: UUID | None) -> list[Revision]:
    """The earlier revisions: all but the current one, which is kept in the list when it is a
    removed row, so that what is left of it is seen."""
    return [each for each in revisions if each.id != current or state_of(each) != FETCHED]


def shown(moment: datetime) -> str:
    """As the console shows a time: UTC, six digits of fraction and ``Z``."""
    return moment.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="microseconds") + "Z"


def digest_of(revisions: Sequence[Revision]) -> str:
    """Of the list a count shows (:func:`listed`)."""
    rows = [
        [str(each.id), each.source_revision, shown(each.fetched_at), state_of(each), each.shared]
        for each in revisions
    ]
    return hashlib.sha256(json.dumps(rows).encode("ascii")).hexdigest()


def chosen(
    revisions: Sequence[Revision], current: UUID | None, named: Sequence[UUID] | None
) -> list[Revision]:
    """The revisions that a removal of ``named``, or with None of all earlier ones, is about:
    those that are fetched or removing. A named one that is removed already needs nothing."""
    earlier = {each.id: each for each in listed(revisions, current)}
    if named is None:
        found = [each for each in earlier.values() if state_of(each) != REMOVED]
    else:
        if len(set(named)) > MOST:
            raise Refused(TOO_MANY)
        if current in named and current not in earlier:
            raise Refused(CURRENT)
        if not set(named) <= earlier.keys():
            raise Refused(UNKNOWN_REVISION)
        found = [earlier[each] for each in dict.fromkeys(named)]
        found = [each for each in found if state_of(each) != REMOVED]
    if len(found) > MOST:
        raise Refused(TOO_MANY)
    return found


def check_digest(
    revisions: Sequence[Revision], current: UUID | None, takes: Sequence[Revision], expected: str
) -> None:
    """Refuses when a fetched revision would be removed by a list that is not the one counted."""
    begins = any(state_of(each) == FETCHED for each in takes)
    if begins and digest_of(listed(revisions, current)) != expected:
        raise Refused(CHANGED)


@dataclass(frozen=True, slots=True, repr=False)
class Count:
    """What a count found. ``sizes``: by content hash, where the role may read them."""

    source_id: UUID
    item: str
    earlier: Sequence[Revision]
    sizes: Mapping[str, int]

    def report(self) -> dict[str, Any]:
        """The first :data:`MOST` of the list, how many more there are, and the digest of all.
        No title, text or hash."""
        return {
            "source": str(self.source_id),
            "item": self.item,
            "revisions": [
                {
                    "id": str(each.id),
                    "source_revision": each.source_revision[:MOST_TEXT],
                    "fetched_at": shown(each.fetched_at),
                    "size": self.sizes.get(each.content_hash or ""),
                    "shared": each.shared,
                    "state": state_of(each),
                }
                for each in self.earlier[:MOST]
            ],
            "more": len(self.earlier[MOST:]),
            "digest": digest_of(self.earlier),
        }
