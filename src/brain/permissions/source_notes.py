"""Which sources of a run may be incomplete (spec D4 ``scope_incomplete``, D5;
``docs/work/M10-11.md`` decision 6).

The engine keeps one note per source: whether its latest finished pass observed the whole source
(``coverage_sources``, M10-10). :func:`partial_sources` reads it for the sources a caller's scope
holds. Only a note that says ``partial = false`` counts as complete, so a source without a note
(no finished pass) is partial. The answer is about the source, never about an item, and a source
outside the scope is left out without being read.

The read goes through the connection given; a failure of it propagates (the caller's fixed
refusal). Nothing is logged.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions.scope_policy import EffectiveScope, answers_for

Conn = psycopg.AsyncConnection[Any]

_COMPLETE = "SELECT source_id FROM coverage_sources WHERE source_id = ANY(%s) AND NOT partial"


async def partial_sources(
    conn: Conn, subject: Subject, scope: EffectiveScope, source_ids: Iterable[UUID]
) -> frozenset[UUID]:
    """The ids in ``source_ids`` that are in ``scope.sources`` and whose latest finished pass was
    partial, or that have finished none. Empty, and nothing read, for a pair
    ``scope_policy.answers_for`` refuses."""
    if not answers_for(subject, scope):
        return frozenset()
    wanted = {value for value in source_ids if type(value) is UUID and value in scope.sources}
    if not wanted:
        return frozenset()
    cursor = await conn.execute(_COMPLETE.encode(), (list(wanted),))
    return frozenset(wanted.difference(row[0] for row in await cursor.fetchall()))
