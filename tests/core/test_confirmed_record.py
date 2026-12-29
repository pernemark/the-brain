"""The second line of defence of ``brain.core.content_writes.record_confirmed``
(``docs/work/M12-100.md`` decision 4): a yes counts for one revision at one path.

SYNTHETIC FIXTURES. Real PostgreSQL.
"""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
import pytest

from brain.core.catalog import snapshot
from brain.core.content_writes import record_confirmed
from brain.core.engine_counts import Counts
from brain.core.item_reads import KNOWN, Read
from tests.core.confirm_support import CLEAN, groups_of
from tests.core.engine_support import make_rig

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(("path", "given"), [("docs/a.md", True), ("docs/other.md", False)])
async def test_a_yes_for_another_path_adds_nobody(engine_url: str, path: str, given: bool) -> None:
    """Mutation: the path left out of the comparison."""
    async with make_rig(engine_url) as rig:
        rig.add("a", CLEAN, "g", path="docs/a.md")
        await rig.sync()
        async with await psycopg.AsyncConnection.connect(rig.url) as conn:
            state = (await snapshot.source_state(conn, rig.source_id))["a"]
            assert state.revision_source is not None
            now = datetime.now(UTC)
            read = Read(KNOWN, now, tuple(groups_of(rig, "g", "h")), now)
            confirmed = (state.revision_source, path)
            await record_confirmed(conn, state, state, confirmed, read, Counts())
        assert await rig.sees("a", "g")
        assert await rig.sees("a", "h") is given
