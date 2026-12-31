"""Slides without text and the figures of a chart, from the real Docling child to ``read``,
``search`` and the MCP tool (M07-19 criteria 2, 3 and 8). Real PostgreSQL, S3, OpenSearch, Zoekt
and Tika. All content is synthetic (``slide_inputs``)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import httpx2
import pytest
from mcp.client.streamable_http import streamable_http_client

from brain.config import Settings
from brain.core.engine_env import Env
from brain.extraction import docling_wire as wire
from brain.extraction import extract_job, extraction_for, load_document, parts_calc
from brain.extraction.extractor import Extractors
from brain.mcp.server import create_mcp_app
from mcp import Client
from tests.api.test_read_end_to_end import Library, both, library, world, zoekt
from tests.api.test_read_pages_without_text import RECORDS, asset_of, body
from tests.extraction import slide_inputs
from tests.extraction.child_adapter import DoclingExtractor
from tests.extraction.job_support import job
from tests.mcp.support import listening
from tests.mcp.test_end_to_end import opened

__all__ = ["both", "library", "world", "zoekt"]
pytestmark = pytest.mark.anyio

MISSING = [{"anchor": f"slide={n}", "reason": "no_text"} for n in (1, 2, 3)]


async def over_mcp(library: Library, asked: list[dict[str, str]]) -> list[bytes]:
    """What the ``read`` tool answers to each of ``asked``: the bytes of the route's answer."""
    settings, reads = opened(library)
    app = create_mcp_app(settings, reads.app)
    token = {"Authorization": f"Bearer {reads.token('user', 'alice')}"}
    answers = []
    async with (
        app.lifespan_context(app),
        listening(app) as url,
        listening(reads.app) as api,
        httpx2.AsyncClient(headers=token) as http_client,
        Client(streamable_http_client(f"{url}/mcp", http_client=http_client)) as mcp,
        httpx.AsyncClient(headers=token, base_url=api) as http,
    ):
        for arguments in asked:
            result = await mcp.call_tool("read", arguments)
            (content,) = result.content
            assert content.type == "text"
            assert not result.is_error, content.text
            route = {name: value for name, value in arguments.items() if name != "asset"}
            direct = await http.get(f"/read/{arguments['asset']}", params=route)
            assert direct.content == content.text.encode()
            answers.append(direct.content)
    return answers


@pytest.mark.parametrize("in_parts", [False, True], ids=["whole", "parts"])
async def test_a_deck_of_pictures_names_every_slide(
    library: Library, monkeypatch: pytest.MonkeyPatch, in_parts: bool
) -> None:
    if in_parts:
        monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 1)
    source = await library.world.source()
    await library.add(source, "onlypictures.pptx", wire.PPTX, slide_inputs.pictures_deck())
    await library.index(source)
    asset, revision = await asset_of(library, "onlypictures.pptx")
    async with library.world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.outcome == "extracted"
    document = await load_document(library.store, record)
    assert document is not None
    assert document.elements == ()
    stored = await library.world.rows("SELECT count(*) FROM extraction_parts")
    assert (stored[0][0] > 0) is in_parts

    async def read(**params: str) -> dict[str, Any]:
        return await body(library, f"/read/{asset}", params)

    async with library.running():
        found = await body(library, "/search", {"query": "onlypictures.pptx"})
        assert asset in [hit["asset"] for hit in found["results"]]
        whole = await read()
        assert (whole["status"], whole["missing"]) == ("ok", MISSING)
        assert all(not result["content"] for result in whole["results"])
        first = await read(range="slide=1")
        assert first["status"] != "no_such_range"
        assert first["missing"] == MISSING[:1]
        assert (await read(range="slide=4"))["status"] == "no_such_range"

    answers = await over_mcp(library, [{"asset": asset}, {"asset": asset, "range": "slide=1"}])
    for answer, missing in zip(answers, (b"slide=3", b"slide=1"), strict=True):
        assert missing in answer
        assert b"no_text" in answer
    counted = await library.world.rows("SELECT pages_without_text FROM extractions")
    assert counted == [(3,)]


async def test_a_category_and_a_series_of_a_chart_are_found(library: Library) -> None:
    source = await library.world.source()
    await library.add(source, "figures.pptx", wire.PPTX, slide_inputs.figures_deck())
    await library.index(source)
    async with library.running():
        for text in ("Summer", slide_inputs.SERIES):
            hit = await library.found(text)
            assert hit["citation"]["anchor"] == "slide=2"
            given = await library.read_cited(hit)
            assert given["citation"] == hit["citation"]
            assert text in given["content"]
            assert hit["content"] in given["content"]


class Older(DoclingExtractor):
    version = f"2/docling-{wire.DOCLING_VERSION}"


async def test_a_stored_deck_is_read_again_once(library: Library) -> None:
    source = await library.world.source()
    await library.add(source, "onlypictures.pptx", wire.PPTX, slide_inputs.pictures_deck())
    env = Env(Settings(), library.world.connect, library.store, lambda: datetime.now(UTC))

    async def run(adapter: DoclingExtractor) -> list[tuple[Any, ...]]:
        await extract_job.build_handler(env, Extractors((adapter,)))(job(source))
        await library.both.index(source)
        return await library.world.rows(RECORDS)

    (old,) = await run(Older())
    assert old[1].startswith("2/")
    # As the release before left it: not counted.
    await library.world.rows("UPDATE extractions SET pages_without_text = NULL RETURNING 1")
    revisions = await library.world.rows("SELECT count(*) FROM asset_revisions")

    new = await run(DoclingExtractor())
    ((_, version, status, record, revision, indexed),) = new
    assert (version, status) == (wire.VERSION, "extracted")
    assert (record != old[3], revision == old[4], indexed > old[5]) == (True, True, True)
    # Nothing was asked of a source: the jobs have no connector, and no revision is new.
    assert await library.world.rows("SELECT count(*) FROM asset_revisions") == revisions
    counted = await library.world.rows(
        "SELECT pages_without_text FROM extractions ORDER BY 1 NULLS LAST"
    )
    assert counted == [(3,), (None,)]

    assert await run(DoclingExtractor()) == new
    assert await library.world.rows("SELECT count(*) FROM extractions") == [(2,)]
