"""Which other sources use the mounted credentials of a source, read for one answer
(``docs/work/M13-28.md`` decision 3). The comparison is ``credential_review_policy``.

The settings count and not only the bindings: a client can take an approval away, and with the
bindings alone it would first make the file one that nobody uses. One statement looks for all names
in the settings of every source, inside PostgreSQL, but for a removed one that no person had
confirmed, and gives the first few users and the count of each name. So no settings are read for
that.

The settings themselves are read of at most :data:`MAX_READ` sources, only of those that have an
approval for one of the names: no draft that nobody approved. One after the other, each let go
before the next, and none that is larger than :data:`MAX_BYTES`. What was not read makes nothing
``known``.

All of it runs on the caller's connection, in the snapshot or under the lock of the answer.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from brain.core.catalog import secret_bindings
from brain.core.catalog.secret_bindings import Bound
from brain.core.catalog.source_overview import state_of
from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import config_digest
from brain.operations import credential_review_policy, settings_review_policy
from brain.operations.address_policy import READ, Address
from brain.operations.console_settings_policy import shown_name, shown_settings
from brain.operations.credential_review_policy import MAX_NAME, MAX_USERS, User, Uses
from brain.operations.read_snapshot import Connection
from brain.operations.settings_review_policy import MAX_ADDRESSES, addresses

MAX_READ: Final = 10
MAX_BYTES: Final = 65_536

# The settings hold a name when any text in them equals it, whatever its key. Those whose settings
# a person confirmed come first, then those approved for the name, then those not removed, then the
# last approved: a client cannot push the real source out with drafts of its own. The numbers and
# lists of the settings are dropped by the path itself, before any name is compared.
#
# The path costs the most, so it runs only for a row whose text holds one of the names, and looks
# for those alone: PostgreSQL writes the name as it writes the settings, so this leaves nothing out,
# and the path decides. It compares by itself, since every text that it gives back is a row (15,000
# in some settings of 64 KiB). The comparison after it takes nothing more away: it tells the planner
# how few rows come. Without it PostgreSQL compiles the statement first, for a second or two.
#
# A removed source that no person had confirmed is not searched: it was never approved or tested, so
# it used no credential, and a client's drafts would make this slower for good
# (``docs/work/M13-17.md``, amendment 6). Each ``OFFSET 0`` keeps the order of the steps.
_USERS: Final = (
    "WITH bound AS (SELECT * FROM unnest(%(ids)s::uuid[], %(bound)s::text[], "
    "%(times)s::timestamptz[]) AS b (source_id, name, bound_at)), "
    "named AS (SELECT source_id, name FROM bound UNION "
    "SELECT h.id, t.value #>> '{}' FROM (SELECT w.id, w.config, (SELECT jsonb_agg(n.name) "
    "FROM unnest(%(names)s::text[]) AS n (name) "
    "WHERE strpos(w.written, to_jsonb(n.name)::text) > 0) AS held "
    "FROM (SELECT s.id, s.config, s.config::text AS written FROM sources AS s "
    "WHERE NOT (s.unconfirmed AND s.removed_at IS NOT NULL) OFFSET 0) AS w OFFSET 0) AS h "
    "CROSS JOIN LATERAL jsonb_path_query(h.config, "
    "'strict $.** ? (@.type() == \"string\" && @ == $held[*])', "
    "jsonb_build_object('held', h.held)) AS t (value) WHERE h.held IS NOT NULL "
    "AND t.value #>> '{}' = ANY (%(names)s::text[])), "
    "placed AS (SELECT n.name AS credential, s.id, s.name, s.enabled, s.removed_at, "
    "b.source_id IS NOT NULL AS approved, count(*) OVER (PARTITION BY n.name) AS users, "
    "row_number() OVER (PARTITION BY n.name ORDER BY s.unconfirmed, b.source_id IS NULL, "
    "s.removed_at IS NOT NULL, b.bound_at DESC NULLS LAST, s.id) AS place "
    "FROM named AS n JOIN sources AS s ON s.id = n.source_id "
    "LEFT JOIN bound AS b ON b.source_id = n.source_id AND b.name = n.name "
    "WHERE s.id <> %(own)s) "
    "SELECT p.credential, p.id, left(p.name, %(length)s), p.enabled, p.removed_at, "
    "EXISTS (SELECT 1 FROM sync_runs AS r WHERE r.source_id = p.id), p.approved, p.users "
    "FROM placed AS p WHERE p.place <= %(most)s ORDER BY p.credential, p.place"
)
# Of the sources with an approval, those to read: switched on first, then the last approved.
_TO_READ: Final = (
    "SELECT s.id FROM sources AS s JOIN unnest(%s::uuid[], %s::timestamptz[]) "
    "AS b (source_id, bound_at) ON b.source_id = s.id "
    "WHERE s.removed_at IS NULL ORDER BY s.enabled DESC, b.bound_at DESC, s.id LIMIT %s"
)
_SETTINGS: Final = (
    "SELECT connector_type, config::text FROM sources "
    "WHERE id = %s AND octet_length(config::text) <= %s"
)


async def _read(conn: Connection, bound: Bound) -> tuple[bool, list[Address]] | None:
    """Whether the approval is for the settings of now, and where the source reads from; None when
    its settings are too large or cannot be read."""
    source_id = bound.binding.source_id
    cursor = await conn.execute(_SETTINGS, (source_id, MAX_BYTES))
    row = await cursor.fetchone()
    if row is None:
        return None
    connector_type, stored = row
    try:  # whatever fails is about this one row, and its text could hold a value
        config = json.loads(stored)
        if config_digest(connector_type, config) != bound.binding.config_digest:
            return False, []
        found = addresses(connector_type, shown_settings(config, source_id))
    except Exception:
        return None
    return True, [each for each in found if each.use == READ and each.understood]


async def _looked_at(
    conn: Connection, bound: Sequence[Bound]
) -> dict[UUID, tuple[bool, list[Address]] | None]:
    by_id = {each.binding.source_id: each for each in bound}
    times = [each.bound_at for each in bound]
    cursor = await conn.execute(_TO_READ, (list(by_id), times, MAX_READ))
    chosen = [row[0] for row in await cursor.fetchall()]
    return {source_id: await _read(conn, by_id[source_id]) for source_id in chosen}


def _origins(
    name: str,
    bound: Iterable[Bound],
    looked: Mapping[UUID, tuple[bool, list[Address]] | None],
) -> frozenset[tuple[Any, ...]]:
    """Where the sources read from that were approved for the name and their settings of now."""
    found = (looked.get(each.binding.source_id) for each in bound if name in each.binding.names)
    return frozenset(place.origin for each in found if each and each[0] for place in each[1])


async def other_users(conn: Connection, source_id: UUID, names: Sequence[str]) -> dict[str, Uses]:
    """The other sources that use each of ``names``, the files that the source's settings name."""
    if not names:
        return {}
    wanted = set(names)
    bound = [
        each
        for each in await secret_bindings.using(conn, names)
        if each.binding.source_id != source_id
    ]
    pairs = [(each, name) for each in bound for name in sorted(each.binding.names & wanted)]
    values = {
        "ids": [each.binding.source_id for each, _ in pairs],
        "bound": [name for _, name in pairs],
        "times": [each.bound_at for each, _ in pairs],
        "names": list(names),
        "own": source_id,
        "length": MAX_NAME + 1,
        "most": MAX_USERS,
    }
    cursor = await conn.execute(_USERS, values)
    rows = await cursor.fetchall()
    looked = await _looked_at(conn, bound) if bound else {}
    users: dict[str, list[User]] = {}
    counts: dict[str, int] = {}
    for name, other, title, enabled, removed_at, has_run, approved, count in rows:
        current: bool | None = False  # without an approval there is nothing to look at
        read: list[Address] = []
        if approved and removed_at is None:
            seen = looked.get(other)
            current = None if seen is None else seen[0]
            read = [] if seen is None else seen[1]
        state = state_of(enabled, removed_at, has_run)
        users.setdefault(name, []).append(User(other, title, state, current, read))
        counts[name] = count
    return {
        name: Uses(tuple(found), counts[name], _origins(name, bound, looked))
        for name, found in users.items()
    }


async def review(
    conn: Connection, source_id: UUID, connector_type: str, config: Mapping[str, Any]
) -> dict[str, Any]:
    """The key ``review`` of an answer: what a person has to look at before the settings are used.
    ``config`` are the stored settings of the source, those that the answer shows."""
    shown = shown_settings(config, source_id)
    found = addresses(connector_type, shown)
    names = sorted({shown_name(name, source_id) for name in referenced_secrets(config)})
    own = await secret_bindings.get(conn, source_id)
    uses = await other_users(conn, source_id, credential_review_policy.placed(names))
    more = max(0, len(found) - MAX_ADDRESSES)
    return {
        "addresses": [each.as_dict() for each in found[:MAX_ADDRESSES]],
        "more": more,
        "access": settings_review_policy.access(connector_type, shown),
        **credential_review_policy.credentials(
            names, own, config_digest(connector_type, config), uses, found, whole=not more
        ),
    }
