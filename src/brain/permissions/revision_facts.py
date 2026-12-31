"""The revision facts a citation needs, for the items a caller may see (spec D4, D5, D9, D13;
``docs/work/M10-11.md`` and, for a revision that is not the current one, ``M10-17.md``).

- :func:`current`: for each asset the caller may see whose current revision is ``fetched``, the
  facts of that revision. Every other id is absent, whatever the reason.
- :func:`pinned`: the facts of the revision a citation named (its ``source_revision``), or
  :data:`UNAVAILABLE` for a visible asset whose revision cannot be read, or ``None``.

The current evidence decides whether the caller may see the asset, and so its current revision
(``brain.permissions.evaluator``, on ``assets.current_evidence_id``). **An older revision needs
more:** the last ``known`` evidence that was recorded for it (``revision_id`` of the row) must name
the caller, or somebody who is let in now could read what the item said before. The last is the one
with the greatest ``read_at``; if several have the same, each must name the caller. Its age does not
matter. So this evidence only refuses: it opens nothing to somebody who may not see the asset now,
and a revision for which none was recorded is unavailable to everybody.

**The connection must hold one snapshot** (``brain.api.snapshot``). The rows are read first and the
decision taken after, so a decision is never older than the row returned. Without a snapshot, a new
text and new rights that are committed between the two would give the older text, taken for the
current one, to a reader who was let in with the new text.

One answer for the invisible, one for the unavailable. A deleted asset, a tombstone, a retired
collection, a disabled source, a source out of scope, evidence that does not grant now and an id
that never existed all give ``None`` (or absence), as ``views.get_asset``. ``UNAVAILABLE`` is given
only for a visible asset, and the same for an unknown revision, one that is not ``fetched``, one of
another asset, and an older one that the caller could not read. It is also the answer when the
asset's current revision is not ``fetched``: the platform then cannot vouch that the item is still
readable at the source (fail closed).

``newer_at_source`` is True exactly when the asset's coverage state is ``stale``; the reason is
never read. Nothing here returns a content hash, evidence id, principal, reason, crawl status or
deletion marker, and nothing is logged.

Errors and snapshot. A failure inside the evaluator is an invisible decision; a failure of a query
this module runs itself propagates (the caller's fixed refusal). Every read goes through the
connection given: nothing here opens a connection or ends a transaction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core import text_policy
from brain.core.principals import PUBLIC, Subject
from brain.permissions import evaluator
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness, names
from brain.permissions.scope_policy import EffectiveScope, answers_for
from brain.permissions.views import VisibleAsset

Conn = psycopg.AsyncConnection[Any]

MAX_ASSETS: Final = 1000
_ASSETS_TEXT = "asset ids must be a list or tuple of at most 1000 ids"
_REVISION_TEXT = "the source revision is not valid"

# Live assets of the scope's sources only (standing rule 2). Every revision is joined on the
# asset's own id, so a revision of another asset never answers.
_COLUMNS = (
    "SELECT a.id, a.source_id, a.collection_id, a.path, a.title, a.canonical_url, "
    "a.current_revision_id, r.id, r.source_revision, r.fetched_at, "
    # An older revision's link may name a commit of a history that the collection has left, or
    # that nobody named: then it is missing (M12-106 decision 11).
    "CASE WHEN r.id = a.current_revision_id OR r.link_history IS NOT DISTINCT FROM k.history "
    "THEN r.canonical_url END, "
    "COALESCE(c.state = 'stale', false)"
)
_ASSETS = (
    " FROM assets a LEFT JOIN coverage_items c ON c.asset_id = a.id "
    "LEFT JOIN collections k ON k.id = a.collection_id "
)
_CURRENT = (
    f"{_COLUMNS}{_ASSETS}"
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "WHERE a.id = ANY(%s) AND a.source_id = ANY(%s) AND a.deleted_at IS NULL"
)
# ``n`` is the current revision when it is fetched. Without it no named revision is joined, and the
# revision columns are null: unavailable, if the asset is visible at all.
#
# For an older revision there is one row for each of its last ``known`` evidence rows ``t`` (more
# than one only with the same ``read_at``), with those of its principals that the caller has too;
# without such evidence ``shared`` is null. Evidence can name 50,000 principals, and there is a row
# for every reconcile: so the last time is found first, and the principals are taken apart in the
# select list, after the joins (below them PostgreSQL did it for every row, 2 s for a year of them).
# None that the caller lacks leaves the database.
_PINNED = (
    f"{_COLUMNS}, CASE WHEN t.id IS NOT NULL THEN ARRAY(SELECT p FROM unnest(t.principals) AS p "
    f"WHERE p IN (SELECT unnest(%s::text[]))) END AS shared{_ASSETS}"
    "LEFT JOIN asset_revisions n ON n.id = a.current_revision_id AND n.asset_id = a.id "
    "AND n.crawl_status = 'fetched' "
    "LEFT JOIN asset_revisions r ON n.id IS NOT NULL AND r.asset_id = a.id "
    "AND r.source_revision = %s AND r.crawl_status = 'fetched' "
    "LEFT JOIN LATERAL (SELECT max(o.read_at) AS read_at FROM permission_evidence o "
    "WHERE r.id <> a.current_revision_id AND o.asset_id = a.id AND o.revision_id = r.id "
    "AND o.status = 'known') last ON true "
    "LEFT JOIN permission_evidence t ON t.asset_id = a.id AND t.revision_id = r.id "
    "AND t.status = 'known' AND t.read_at = last.read_at "
    "WHERE a.id = %s AND a.source_id = ANY(%s) AND a.deleted_at IS NULL"
)


class Unavailable(Enum):
    """The type of :data:`UNAVAILABLE`, its only value."""

    UNAVAILABLE = "unavailable"


UNAVAILABLE: Final = Unavailable.UNAVAILABLE
"""The asset is visible and the revision asked for cannot be read. It never says why."""


@dataclass(frozen=True, repr=False)
class RevisionFacts:
    """What a citation needs of one revision of an asset the caller may see. ``captured_at`` is in
    UTC; ``revision_link`` is the link stored with the revision: that of its last fetch or listing
    while it was current (M12-106)."""

    asset: VisibleAsset
    revision_id: UUID
    source_revision: str
    captured_at: datetime
    revision_link: str | None
    newer_at_source: bool

    def __repr__(self) -> str:
        return f"<RevisionFacts asset={self.asset.id} revision={self.revision_id}>"


def _facts(row: Sequence[Any]) -> RevisionFacts:
    revision_id, source_revision, fetched_at, link, newer = row[7:]
    return RevisionFacts(
        asset=VisibleAsset(*row[:7]),
        revision_id=revision_id,
        source_revision=source_revision,
        captured_at=fetched_at.astimezone(UTC),
        revision_link=link,
        newer_at_source=newer,
    )


def _was_named(subject: Subject, shared: list[str] | None) -> bool:
    return shared is not None and names(subject, tuple(shared))


async def current(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    asset_ids: Sequence[UUID],
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
) -> dict[UUID, RevisionFacts]:
    """The facts of the current revision of each asset in ``asset_ids`` that ``subject`` may see
    within ``scope`` now and whose current revision is ``fetched``; every other id is absent.

    ``ValueError`` (fixed text) when ``asset_ids`` is not exactly a ``list`` or ``tuple`` or holds
    more than :data:`MAX_ASSETS`, before any read."""
    if type(asset_ids) is not list and type(asset_ids) is not tuple:
        raise ValueError(_ASSETS_TEXT)
    if len(asset_ids) > MAX_ASSETS:
        raise ValueError(_ASSETS_TEXT)
    wanted = list(dict.fromkeys(value for value in asset_ids if type(value) is UUID))
    if not answers_for(subject, scope) or not scope.sources or not wanted:
        return {}
    cursor = await conn.execute(_CURRENT.encode(), (wanted, list(scope.sources)))
    found = {facts.asset.id: facts for facts in map(_facts, await cursor.fetchall())}
    allowed = await evaluator.visible(
        conn, subject, scope, list(found), freshness=freshness, cache=cache
    )
    return {key: found[key] for key in wanted if key in found and key in allowed}


async def pinned(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    asset_id: UUID,
    source_revision: str,
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
) -> RevisionFacts | Unavailable | None:
    """The facts of the revision of ``asset_id`` named ``source_revision`` (the text a citation
    carries), ``None`` when ``subject`` may not see the asset within ``scope`` now, or
    :data:`UNAVAILABLE` when it may but that revision, or the current one, is not ``fetched``, or
    that revision is an older one whose last ``known`` evidence does not name ``subject``.
    ``conn`` must hold one snapshot (above).

    ``ValueError`` (fixed text) when ``source_revision`` is not exactly a ``str``, is blank or is
    not text the catalog can store, before any read."""
    if (
        not text_policy.text_ok(source_revision, text_policy.MAX_STORED_KEY_BYTES)
        or not source_revision.strip()
    ):
        raise ValueError(_REVISION_TEXT)
    if not answers_for(subject, scope) or not scope.sources or type(asset_id) is not UUID:
        return None
    held = [PUBLIC, *(principal.value for principal in subject.principals)]
    cursor = await conn.execute(
        _PINNED.encode(), (held, source_revision, asset_id, list(scope.sources))
    )
    rows = await cursor.fetchall()
    if not rows:
        return None
    decision = await evaluator.decide(
        conn, subject, scope, asset_id, freshness=freshness, cache=cache
    )
    if not decision.visible:
        return None
    *found, _ = rows[0]
    current_id, revision_id = found[6:8]
    if revision_id is None:
        return UNAVAILABLE
    if revision_id != current_id and not all(_was_named(subject, row[-1]) for row in rows):
        return UNAVAILABLE
    return _facts(found)
