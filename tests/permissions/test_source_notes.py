"""``brain.permissions.source_notes`` (M10-11 criterion 9). Real PostgreSQL, synthetic data only."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.permissions.source_notes import partial_sources
from tests.permissions.leak.test_catalog_leaks import LooseScope
from tests.permissions.support import AConn, new_source, scope, user

pytestmark = pytest.mark.anyio
ALICE = user("alice", "fake:team/readers")


class Recording:
    """The given connection, keeping the parameters of every statement."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.params: list[Any] = []

    async def execute(self, query: Any, params: Any = None) -> Any:
        self.params.append(params)
        return await self.inner.execute(query, params)


async def noted(conn: AConn, partial: bool | None) -> UUID:
    source = await new_source(conn)
    if partial is not None:
        await conn.execute(
            "INSERT INTO coverage_sources (source_id, partial, finished_at) VALUES (%s, %s, now())",
            (source, partial),
        )
    return source


async def test_partial_and_missing_notes_of_the_scope(aconn: AConn) -> None:
    partial, complete, missing = [await noted(aconn, value) for value in (True, False, None)]
    outside = await noted(aconn, True)
    held = scope(partial, complete, missing, principals=ALICE)
    recording: Any = Recording(aconn)
    asked: list[Any] = [partial, complete, missing, outside, uuid4(), str(partial), None, [1]]
    found = await partial_sources(recording, ALICE, held, asked)
    assert found == {partial, missing}
    assert type(found) is frozenset
    # Nothing about a source outside the scope is read.
    assert [set(values) for (values,) in recording.params] == [{partial, complete, missing}]
    # Only what is asked for is answered.
    assert await partial_sources(aconn, ALICE, held, [complete]) == frozenset()
    assert await partial_sources(aconn, ALICE, held, (missing,)) == {missing}


async def test_a_refused_pair_and_an_empty_question_read_nothing(aconn: AConn) -> None:
    source = await noted(aconn, True)
    held = scope(source, principals=ALICE)
    recording: Any = Recording(aconn)
    wide = user("alice", "fake:team/readers", "fake:team/more")
    loose = LooseScope(held.sources, held.principals, narrowed=False)
    for subject, chosen in ((wide, held), (ALICE, scope(source)), (ALICE, loose)):
        assert await partial_sources(recording, subject, chosen, [source]) == frozenset()
    for asked in ([], [uuid4()], [str(source)]):
        assert await partial_sources(recording, ALICE, held, asked) == frozenset()  # type: ignore[arg-type]
    assert recording.params == []
    assert await partial_sources(recording, ALICE, held, [source]) == {source}


async def test_a_failing_query_propagates(aconn: AConn) -> None:
    source = await noted(aconn, True)

    class Failing:
        async def execute(self, query: Any, params: Any = None) -> Any:
            raise psycopg.OperationalError("notes unavailable")

    failing: Any = Failing()
    with pytest.raises(psycopg.OperationalError):
        await partial_sources(failing, ALICE, scope(source, principals=ALICE), [source])
