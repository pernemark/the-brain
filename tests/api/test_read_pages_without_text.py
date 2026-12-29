"""Pages of a PDF from which no text was read, from the real Tika to ``read`` (M07-15 criteria 1,
2, 3 and 6). Real PostgreSQL, S3, OpenSearch, Zoekt and Tika. All content is synthetic."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core.engine_env import Env
from brain.extraction import (
    PageAnchor,
    anchor_text,
    excerpt_at,
    extract_job,
    extraction_for,
    load_document,
    parts_calc,
)
from brain.extraction.extractor import Extractors
from brain.extraction.parts_excerpt import parts_excerpt_for
from brain.extraction.tika_extractor import TikaExtractor
from brain.testing import services
from tests.api.test_read_end_to_end import Library, both, library, world, zoekt
from tests.extraction.job_support import job
from tests.extraction.tika_inputs import PDF, corrupt_pdf, inputs
from tests.extraction.tika_scan_inputs import (
    KNOWN_LIMIT_PAGE,
    PAGE_TEXTS,
    eight_pages,
    pictures_alone,
)

__all__ = ["both", "library", "world", "zoekt"]
pytestmark = pytest.mark.anyio


async def asset_of(library: Library, name: str) -> tuple[str, UUID]:
    """The item's asset id and current revision id."""
    async with library.world.connect() as conn:
        cursor = await conn.execute(
            "SELECT id, current_revision_id FROM assets WHERE external_id = %s", (name,)
        )
        row = await cursor.fetchone()
    assert row is not None
    return str(row[0]), row[1]


async def body(library: Library, path: str, params: dict[str, str]) -> dict[str, Any]:
    reads = library.reads
    response = await reads.get(path, reads.token("user", "alice"), params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def test_the_pages_without_text_are_named_and_a_scan_is_found_by_its_title(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 1)
    source = await library.world.source()
    await library.add(source, "mixed.pdf", PDF, eight_pages())
    await library.add(source, "onlypictures.pdf", PDF, pictures_alone())
    async with library.running():
        await library.index(source)
        _, revision = await asset_of(library, "mixed.pdf")
        async with library.world.connect() as conn:
            record = await extraction_for(conn, revision)
        assert record is not None
        document = await load_document(library.store, record)
        assert document is not None

        # 1: the table of the work file; page 7, a page number beside a scan, is the known limit.
        failures = [(anchor_text(f.anchor), f.reason) for f in document.part_failures]
        assert failures == [("page=2-5", "no_text")]
        assert [e.text for e in document.elements] == [
            PAGE_TEXTS[1],
            PAGE_TEXTS[6],
            str(KNOWN_LIMIT_PAGE),
            PAGE_TEXTS[8],
        ]

        # 3: a page of the run is found, the same from the parts and from the whole result.
        third = PageAnchor(3, 3)
        expected = excerpt_at(document, third, limit=100_000)
        assert expected is not None
        async with library.world.connect() as conn:
            got = await parts_excerpt_for(
                conn, library.store, record, third, start=0, limit=100_000, max_failures=100
            )
        assert got == expected
        asset, _ = await asset_of(library, "mixed.pdf")
        given = await body(library, f"/read/{asset}", {"range": "page=3"})
        assert given["status"] == "ok"
        assert given["missing"] == [{"anchor": "page=2-5", "reason": "no_text"}]
        assert PAGE_TEXTS[1] not in str(given["results"])

        # 2: pictures alone.
        scan, revision = await asset_of(library, "onlypictures.pdf")
        async with library.world.connect() as conn:
            record = await extraction_for(conn, revision)
        assert record is not None
        assert record.outcome == "extracted"
        document = await load_document(library.store, record)
        assert document is not None
        assert document.elements == ()
        assert [anchor_text(f.anchor) for f in document.part_failures] == ["page=1-3"]
        found = await body(library, "/search", {"query": "onlypictures.pdf"})
        assert scan in [hit["asset"] for hit in found["results"]]
        given = await body(library, f"/read/{scan}", {})
        assert given["status"] == "ok"
        assert given["missing"] == [{"anchor": "page=1-3", "reason": "no_text"}]
        assert all(not result["content"] for result in given["results"])

    counted = await library.world.rows("SELECT pages_without_text FROM extractions ORDER BY 1")
    assert counted == [(3,), (4,)]


class Older(TikaExtractor):
    version = "1/tika-4.3.0/t240s/h512m"


RECORDS = (
    "SELECT a.external_id, e.extractor_version, e.status, e.id, i.revision_id, i.indexed_at "
    "FROM assets a JOIN revision_extractions l ON l.revision_id = a.current_revision_id "
    "JOIN extractions e ON e.id = l.extraction_id "
    "LEFT JOIN search_index_entries i ON i.asset_id = a.id ORDER BY 1"
)


async def test_stored_documents_are_read_again_once(library: Library) -> None:
    source = await library.world.source()
    await library.add(source, "scan.pdf", PDF, pictures_alone())
    await library.add(source, "other.rtf", *inputs()["rtf"])
    await library.add(source, "broken.pdf", PDF, corrupt_pdf())
    settings = Settings(tika_endpoint=services.require(services.TIKA_URL))
    env = Env(settings, library.world.connect, library.store, lambda: datetime.now(UTC))
    url = services.require(services.TIKA_URL)

    async def run(adapter: TikaExtractor) -> list[tuple[Any, ...]]:
        await extract_job.build_handler(env, Extractors((adapter,)))(job(source))
        await library.both.index(source)
        return await library.world.rows(RECORDS)

    old = await run(Older(url))
    assert [row[1][0] for row in old] == ["1", "1", "1"]
    # As the release before left them: not counted.
    await library.world.rows("UPDATE extractions SET pages_without_text = NULL RETURNING 1")

    async with library.running():
        scan, _ = await asset_of(library, "scan.pdf")
        served = await body(library, f"/read/{scan}", {})
    assert served["status"] == "ok"
    revisions = await library.world.rows("SELECT count(*) FROM asset_revisions")

    new = await run(TikaExtractor(url))
    assert [row[1] for row in new] == [TikaExtractor.version] * 3
    assert [row[2] for row in new] == ["failed", "extracted", "extracted"]
    assert all(
        row[4] is not None and row[5] > before[5] for row, before in zip(new, old, strict=True)
    )
    # Nothing was asked of a source: the jobs have no connector, and no revision is new.
    assert await library.world.rows("SELECT count(*) FROM asset_revisions") == revisions
    counted = await library.world.rows(
        "SELECT pages_without_text FROM extractions "
        f"WHERE starts_with(extractor_version, '{TikaExtractor.version[:2]}') ORDER BY 1"
    )
    assert counted == [(3,), (None,), (None,)]

    assert await run(TikaExtractor(url)) == new
    assert await library.world.rows("SELECT count(*) FROM extractions") == [(6,)]
