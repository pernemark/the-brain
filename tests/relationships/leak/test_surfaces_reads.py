"""``docs/work/M10-21.md`` criterion 6: the two reads before the rows of ``related`` fail on hop
two as the row read does (``test_surfaces.py``). SYNTHETIC graph."""

from __future__ import annotations

import logging
from typing import Any, cast

import psycopg
import pytest

from tests.relationships.leak.cases import build_case
from tests.relationships.leak.graph_corpus import leaks, public_view
from tests.relationships.leak.test_surfaces import chain
from tests.relationships.support import AConn

pytestmark = pytest.mark.anyio
CANDIDATES, SET_READ = "WITH chosen AS", "WITH wanted AS"


class FailOnSecond:
    """The given connection, except that the second statement with ``marker`` fails."""

    def __init__(self, inner: AConn, marker: str) -> None:
        self.inner, self.marker = inner, marker
        self.seen = 0

    async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if self.marker in text:
            self.seen += 1
            if self.seen == 2:
                return await self.inner.execute(b"SELECT 1 / 0")
        return await self.inner.execute(query, params, **options)


@pytest.mark.usefixtures("set_read_on")
@pytest.mark.parametrize("marker", [CANDIDATES, SET_READ], ids=["candidates", "set-read"])
async def test_a_failing_read_on_hop_two_propagates_without_hidden_data(
    aconn: AConn, migrated_database_url: str, caplog: pytest.LogCaptureFixture, marker: str
) -> None:
    caplog.set_level(logging.DEBUG)
    case = await build_case(aconn, "evidence_only_out", "revoked", 2)
    await case.switch_on()
    before = await case.graph.call(case.root.asset_id)
    failing = FailOnSecond(aconn, marker)
    with pytest.raises(psycopg.errors.DivisionByZero) as raised:
        await case.graph.call(case.root.asset_id, conn=cast(AConn, failing))
    assert failing.seen == 2
    canaries, hidden = case.graph.part.all_canaries(), await case.graph.hidden_ids()
    for error in chain(raised.value):
        text = f"{error!s} {error!r} {error.args!r}"
        assert leaks(text, canaries, hidden) == []
    assert leaks(caplog.text, canaries, hidden) == []
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as other:
        after = await case.graph.call(case.root.asset_id, conn=other)
    assert public_view(after) == public_view(before)
