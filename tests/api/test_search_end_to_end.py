"""``GET /search`` on real PostgreSQL, OpenSearch and Zoekt, with the clients the app opens from
its settings (M10-3 criteria 2 and 10). Synthetic data only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from brain.api.citation_policy import captured_text
from brain.extraction.anchor_calc import anchor_text
from tests.api.read_support import Reads, pool_settings, reads_app
from tests.api.search_support import SEARCH, people
from tests.search.combined_support import Both
from tests.search.conftest import both, world, zoekt
from tests.search.support import lines

__all__ = ["both", "world", "zoekt"]

pytestmark = pytest.mark.anyio

CANARY = "LEAKCANARYM103"


@asynccontextmanager
async def running(both: Both, tmp_path: Path) -> AsyncIterator[Reads]:
    settings = pool_settings(
        both.world.connect.url,
        tmp_path,
        search_url=both.world.url,
        search_index=both.world.alias,
        zoekt_url=both.code.zoekt_url,
    )
    reads = reads_app(settings, mapping=people())
    async with reads.app.router.lifespan_context(reads.app):
        yield reads


async def made(both: Both) -> tuple[Any, Any, dict[str, Any]]:
    """A wiki page, and a file that is in both indexes."""
    pages, repo = await both.world.source(), await both.code.source()
    page = await both.world.add(
        pages,
        "page",
        lines("intro", f"the needle of {CANARY}text on a page"),
        title=f"{CANARY}title",
        path=f"wiki/{CANARY}path.md",
    )
    await both.world.execute(
        "UPDATE assets SET canonical_url = 'https://example.test/page' WHERE id = %s", page
    )
    files = await both.files(
        repo, 1, {"code.py": f"first\nthe needle of {CANARY}text\n".encode()}, documents=True
    )
    await both.world.execute(
        "UPDATE assets SET canonical_url = 'https://git.example.test/code' WHERE id = %s",
        files.assets["code.py"],
    )
    await both.index(pages, repo)
    await both.serve(files)
    return pages, repo, {"page": page, "code.py": files.assets["code.py"]}


async def get(reads: Reads, who: str, text: str) -> Any:
    return await reads.get(SEARCH, reads.token("user", who), params={"query": text})


async def test_a_page_and_a_file_are_found_and_cited(both: Both, tmp_path: Path) -> None:
    """2."""
    pages, repo, assets = await made(both)
    async with running(both, tmp_path) as reads:
        response = await get(reads, "alice", "needle")
        assert response.status_code == 200, response.text
        body = response.json()
        results = {result["asset"]: result for result in body["results"]}
        assert set(results) == {str(asset) for asset in assets.values()}
        expected = await both.search("needle", pages, repo)
        assert [r["asset"] for r in body["results"]] == [
            str(hit.facts.asset.id) for hit in expected.hits
        ]
        for hit in expected.hits:
            result = results[str(hit.facts.asset.id)]
            rows = await both.world.rows(
                "SELECT r.id, r.source_revision, r.fetched_at, "
                "COALESCE(r.canonical_url, a.canonical_url) FROM assets a "
                "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.id = %s",
                hit.facts.asset.id,
            )
            ((revision, label, fetched, link),) = rows
            anchor = hit.pieces[0].anchor
            assert anchor is not None
            assert result["citation"] == {
                "link": link,
                "revision": label,
                "revision_id": str(revision),
                "captured_at": captured_text(fetched),
                "anchor": anchor_text(anchor),
            }
            assert result["content"] == hit.pieces[0].text

        nothing = await get(reads, "eve", "zzzznothingholdsthis")
        hidden = await get(reads, "eve", "needle")
        assert nothing.status_code == 200
        assert nothing.json()["results"] == []
        assert hidden.content == nothing.content


async def test_source_text_stays_in_its_fields_and_nothing_is_logged(
    both: Both, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """10: canaries in title, path and text, a query and a principal; no engine stores what bounds
    a reuse of the answer."""
    await made(both)
    query = f"{CANARY}text needle {CANARY}query"
    caplog.set_level(logging.DEBUG)
    async with running(both, tmp_path) as reads:
        caplog.clear()
        response = await get(reads, "alice", query)
        records = list(caplog.records)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["results"]) == 2
    for result in body["results"]:
        for field in ("title", "path", "content"):
            result.pop(field)
    assert CANARY not in json.dumps(body)
    assert "fresh_until" not in response.text
    assert sorted(response.headers) == [
        "cache-control",
        "content-length",
        "content-type",
        "x-request-id",
    ]
    assert CANARY not in str(response.headers)
    logged = "".join(f"{r.getMessage()} {getattr(r, 'fields', '')} {r.args}" for r in records)
    assert logged
    assert CANARY not in logged
    assert "user/alice" not in logged
