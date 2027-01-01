"""No old title or link stays beside a new path or revision (``docs/work/M12-118.md`` decision 8,
criterion 7). Real PostgreSQL. SYNTHETIC FIXTURES."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import psycopg
import pytest

from brain.core.catalog import assets, failures
from brain.core.catalog.revisions import RevisionInput
from tests.core.engine_support import Rig, make_rig
from tests.core.name_support import (
    NEW_LINK,
    NEW_PATH,
    NEW_TITLE,
    OLD_LINK,
    OLD_PATH,
    OLD_TITLE,
    LargeCalling,
    LargeCallless,
    named,
    shown_name,
    textless,
)
from tests.core.test_one_moment import HANDLERS, run

pytestmark = pytest.mark.anyio
OLD = (OLD_PATH, OLD_TITLE, OLD_LINK)


@pytest.mark.parametrize("held", [False, True], ids=["had no text", "had a text"])
@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("shape", [LargeCalling, LargeCallless])
async def test_too_large_and_renamed_in_one_step(
    engine_url: str, shape: type[LargeCalling], handler: str, held: bool
) -> None:
    async with make_rig(engine_url, connector_cls=shape) as rig:
        named(rig, "x", "g")
        rig.backend.lists_links = True
        if not held:
            textless(rig, "x", "large")
        await rig.sync()
        await rig.reconcile()
        assert await shown_name(rig, "x") == OLD
        textless(rig, "x", "large")
        rig.backend.rename("x", NEW_PATH)
        rig.backend.retitle("x", NEW_TITLE)
        rig.backend.links["x"] = NEW_LINK
        rig.backend.change("x", b"a new text")
        await run(rig, handler)
        path, title, link = await shown_name(rig, "x")
        if held:  # a text that is held keeps all three
            assert (path, title, link) == OLD
        else:
            assert path == NEW_PATH
            assert title != OLD_TITLE
            assert link != OLD_LINK


Write = Callable[[Rig, psycopg.AsyncConnection[object]], Awaitable[object]]


def change(path: str | None, revision: RevisionInput | None) -> Write:
    async def write(rig: Rig, conn: psycopg.AsyncConnection[object]) -> object:
        applied = assets.Change(
            rig.source_id, "x", "changed", "synthetic-key", path=path, revision=revision
        )
        return await assets.apply_change(conn, applied)

    return write


async def failed(rig: Rig, conn: psycopg.AsyncConnection[object]) -> object:
    return await failures.record_failed(
        conn,
        rig.source_id,
        "x",
        "synthetic-key",
        path=NEW_PATH,
        reason="synthetic",
        source_revision="synthetic-2",
    )


SKIPPED = RevisionInput("synthetic-2", "skipped", reason="synthetic")
WRITES = {
    "a new path": (change(NEW_PATH, None), True),
    "a new revision": (change(None, SKIPPED), True),
    "neither": (change(OLD_PATH, None), False),
    "a change that could not be recorded": (failed, True),
}


@pytest.mark.parametrize("held", [False, True], ids=["without text", "with a text"])
@pytest.mark.parametrize("what", WRITES)
async def test_what_a_write_without_title_and_link_keeps(
    engine_url: str, what: str, held: bool
) -> None:
    write, leaves = WRITES[what]
    async with make_rig(engine_url) as rig:
        named(rig, "x", "g")
        rig.backend.lists_links = True
        if not held:
            rig.backend.skipped["x"] = "synthetic"
        else:
            await rig.sync()
        await rig.reconcile()
        assert ((await rig.current_revision("x"))[1] == "fetched") is held
        async with await psycopg.AsyncConnection.connect(rig.url) as conn:
            await conn.execute(
                "UPDATE assets SET title = %s, canonical_url = %s", (OLD_TITLE, OLD_LINK)
            )
        async with await psycopg.AsyncConnection.connect(rig.url) as conn:
            await write(rig, conn)
        _, title, link = await shown_name(rig, "x")
        # a text that stays held keeps its name; a new revision takes its place
        keeps = not leaves or (held and what in ("a new path",))
        assert (title, link) == ((OLD_TITLE, OLD_LINK) if keeps else (None, None))
