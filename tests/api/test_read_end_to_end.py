"""What ``GET /search`` cites is read back by ``GET /read/{asset_id}`` (M10-4 criteria 3 and 4), on
real PostgreSQL, S3, OpenSearch, Zoekt, Tika and Docling, with the clients the app opens from its
settings. Every file is made here and every word is invented.

The hits in a deck, a Word file and a workbook are on the last slide, section and sheet of a file
short enough for one chunk: search cites them rightly since M08-21.
"""

from __future__ import annotations

import dataclasses
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pptx
import pytest
from docx import Document as new_docx
from docx.oxml.ns import qn

from brain.config import Settings
from brain.connectors.github import git_path_policy as paths
from brain.core.catalog import assets
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.engine_env import Env
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import docling_wire as wire
from brain.extraction import (
    extract_job,
    extraction_for,
    load_document,
    parse_anchor,
    stands_at,
)
from brain.testing import services
from brain.testing.fake_git import add_commits
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.item_support import checked
from tests.api.read_support import Reads, pool_settings, reads_app
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.org_engine_support import org_rig
from tests.connectors.github.org_fake import ALPHA
from tests.core.conftest import S3Env
from tests.extraction import docling_inputs, tika_inputs
from tests.extraction.child_adapter import production_extractors as with_child
from tests.extraction.job_support import job
from tests.search.combined_support import Both
from tests.search.conftest import both, world, zoekt
from tests.search.support import ALICE

__all__ = ["both", "world", "zoekt"]
pytestmark = pytest.mark.anyio

COLLABORATOR = "github:user/github.com/7"  # of the synthetic organisation


class Library:
    """The items of one database, in both indexes, and the app over them."""

    def __init__(self, both: Both, s3: S3Env, secrets: Path) -> None:
        self.both, self.world, self.s3, self.secrets = both, both.world, s3, secrets
        for file in s3.secrets_dir.iterdir():
            (secrets / file.name).write_text(file.read_text())
        self.store = S3ContentStore(s3.settings, both.world.connect)
        both.world.store = both.code.store = self.store  # type: ignore[assignment]
        self.reads: Reads

    async def add(self, source: UUID, name: str, media_type: str, content: bytes) -> str:
        """A new current revision of the item ``name``; its name at the source."""
        revision = f"rev-{uuid4().hex}"
        link = f"https://example.test/{name}"
        ref = await self.store.put(content, media_type)
        observed = RevisionInput(
            revision,
            content_hash=ref.content_hash,
            media_type=media_type,
            canonical_url=link,
            fetched_at=datetime.now(UTC),
        )
        change = Change(
            source,
            name,
            "added",
            revision,
            path=f"docs/{name}",
            canonical_url=link,
            revision=observed,
        )
        async with self.world.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        await self.world.grant(done.asset_id, (ALICE,))
        return revision

    async def index(self, source: UUID) -> None:
        """The ``extract`` job with the production adapters, then the ``index`` job."""
        settings = Settings(tika_endpoint=services.require(services.TIKA_URL))
        env = Env(settings, self.world.connect, self.store, lambda: datetime.now(UTC))
        handler = extract_job.build_handler(env, with_child(settings))
        await handler(job(source))
        await self.both.index(source)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        settings = pool_settings(
            self.world.connect.url,
            self.secrets,
            search_url=self.world.url,
            search_index=self.world.alias,
            zoekt_url=self.both.code.zoekt_url,
            content_store_endpoint=self.s3.endpoint,
            content_store_bucket=self.s3.settings.content_store_bucket,
            content_store_region="us-east-1",
        )
        self.reads = reads_app(
            settings, mapping=FakeMappingProvider(direct={"alice": [ALICE, COLLABORATOR]})
        )
        async with self.reads.app.router.lifespan_context(self.reads.app):
            yield

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        response = await self.reads.get(path, self.reads.token("user", "alice"), params=params)
        assert response.status_code == 200, response.text
        return response

    async def found(self, text: str) -> dict[str, Any]:
        """The one result ``GET /search`` gives for ``text``."""
        (result,) = (await self._get("/search", {"query": text})).json()["results"]
        assert text in result["content"]
        return dict(result)

    async def read(self, asset: str, **params: str) -> dict[str, Any]:
        """The one result of ``GET /read``, whole."""
        body = checked(await self._get(f"/read/{asset}", params))
        assert (body["status"], body["next"]) == ("ok", None)
        return dict(body["results"][0])

    async def read_cited(self, hit: dict[str, Any]) -> dict[str, Any]:
        """The read at what ``hit`` cites: its revision and its anchor."""
        cited = hit["citation"]
        given = await self.read(hit["asset"], revision=cited["revision"], range=cited["anchor"])
        assert given["asset"] == hit["asset"]
        assert given["citation"]["revision_id"] == cited["revision_id"]
        return given


@pytest.fixture
def library(both: Both, s3_env: S3Env, tmp_path: Path) -> Library:
    secrets = tmp_path / "app-secrets"
    secrets.mkdir()
    return Library(both, s3_env, secrets)


# --- criterion 3: a file at a commit --------------------------------------------------------------

TOOL = b"src/tool.py"
OLD = b"import os\n\n\ndef prune(tree):\n    return tree.oldquince()\n"
NEW = b"import os\n\n\ndef prune(tree):\n    log(tree)\n    return tree.newmedlar()\n"


@pytest.mark.usefixtures("git")
async def test_a_file_is_read_at_the_commit_that_was_cited(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = library.both.code
    url = library.world.connect.url
    async with org_rig(url, tmp_path / "hub", monkeypatch, only=[ALPHA]) as rig:
        rig.env = dataclasses.replace(rig.env, store=library.store, clock=lambda: datetime.now(UTC))
        code.mirrors = tmp_path / "hub" / "mirrors"
        code.sources.append(rig.source_id)
        external = paths.file_id(ALPHA, TOOL)

        async def pushed(content: bytes) -> str:
            (head,) = await add_commits(rig.remotes.paths[ALPHA], [{TOOL: content}])
            rig.model.touch()
            await rig.sync()
            await rig.reconcile()
            await library.index(rig.source_id)
            await code.index(rig.source_id)
            assert (await rig.current_evidence(external))[1].count(COLLABORATOR) == 1
            return head

        async with library.running():
            first = await pushed(OLD)
            hit = await library.found("oldquince")
            assert hit["citation"]["anchor"] == "lines=5"
            assert first in hit["citation"]["link"]
            revision = paths.revision(paths.blob_id(OLD, 40))
            assert hit["citation"]["revision"] == revision
            assert revision.startswith("git:")
            given = await library.read_cited(hit)
            assert given["content"] == "    return tree.oldquince()\n"
            assert given["content"].rstrip("\n") == hit["content"].rstrip("\n")
            assert given["citation"] == hit["citation"]
            assert given["warnings"] == []
            assert (await library.read(hit["asset"]))["content"].encode() == OLD

            second = await pushed(NEW)
            assert second != first
            newer = await library.found("newmedlar")
            assert newer["asset"] == hit["asset"]
            assert second in newer["citation"]["link"]
            assert newer["citation"]["anchor"] == "lines=6"
            now = await library.read_cited(newer)
            assert now["content"] == "    return tree.newmedlar()\n"
            assert now["citation"] == newer["citation"]
            assert (await library.read(hit["asset"]))["content"].encode() == NEW

            old = await library.read_cited(hit)  # the citation given before the commit
            assert old["content"] == given["content"]
            assert old["citation"] == given["citation"]
            assert first in old["citation"]["link"]
            assert old["warnings"] == ["stale"]
            whole = await library.read(hit["asset"], revision=revision)
            assert whole["content"].encode() == OLD

            never = paths.revision(paths.blob_id(b"never committed\n", 40))
            body = checked(await library._get(f"/read/{hit['asset']}", {"revision": never}))
            assert body["status"] == "revision_unavailable"


# --- criterion 4: documents -----------------------------------------------------------------------


def deck(last: str, notes: str) -> bytes:
    """Three short slides, the last with notes."""
    made = pptx.Presentation()
    for title, body in (("Orchard plan", "Apples first"), ("Cellar", "Keep cool"), ("Work", last)):
        slide = made.slides.add_slide(made.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
    frame = slide.notes_slide.notes_text_frame
    assert frame is not None
    frame.text = notes
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def word(last: str, *, lost_table: bool = False) -> bytes:
    """Words before the first heading, then two sections; with ``lost_table`` a table in the last
    that cannot be read."""
    made = new_docx()
    made.add_paragraph("Opening words.")
    for title, body in (("Orchards", "Apples grow in rows."), ("Cellars", last)):
        made.add_heading(title, 1)
        made.add_paragraph(body)
    if lost_table:
        cell = made.add_table(rows=2, cols=2).rows[0].cells[0]._tc.get_or_add_tcPr()
        cell.append(cell.makeelement(qn("w:gridSpan"), {qn("w:val"): "x"}))
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def workbook(last: str) -> bytes:
    first: dict[tuple[int, int], object] = {(1, 1): "fruit", (2, 1): "quince"}
    second: dict[tuple[int, int], object] = {(3, 2): "tool", (4, 2): last}
    return docling_inputs.workbook([("Data", first, False), ("Barn", second, False)])


def pdf(last: str) -> bytes:
    """A first page long enough for a chunk of its own, then two short ones."""
    return tika_inputs.pdf(("orchard " * 499, "Beta page text", f"Gamma page with {last}"))


HTML = b"""<html><body>
<h1>Cellars</h1>
<p>Doors stay <b>shut</b> &amp; barred
against the <em>zwetschge</em> thief.</p>
</body></html>
"""


async def one(library: Library, media_type: str, content: bytes) -> UUID:
    source = await library.world.source()
    await library.add(source, "item", media_type, content)
    await library.index(source)
    return source


async def reads_what_it_cites(library: Library, text: str, anchor: str) -> dict[str, Any]:
    """The place search cites for ``text`` is where it stands, and the read there holds all of
    what search showed."""
    hit = await library.found(text)
    given = await library.read_cited(hit)
    assert hit["citation"]["anchor"] == anchor
    assert given["citation"] == hit["citation"]
    assert text in given["content"]
    assert hit["content"] in given["content"]
    return hit


async def test_a_deck_is_read_on_its_last_slide_and_in_its_notes(library: Library) -> None:
    source = await one(library, wire.PPTX, deck("Prune the zwetschge", "Mention the ladder"))
    async with library.running():
        cited = [
            await reads_what_it_cites(library, "zwetschge", "slide=3"),
            await reads_what_it_cites(library, "ladder", "slide=3/notes"),
        ]
        await library.add(source, "item", wire.PPTX, deck("Plant a mulberry", "Bring a spade"))
        await library.index(source)
        await reads_what_it_cites(library, "mulberry", "slide=3")
        await reads_what_it_cites(library, "spade", "slide=3/notes")
        for hit in cited:
            old = await library.read_cited(hit)
            assert hit["content"] in old["content"]
            assert (old["citation"], old["warnings"]) == (hit["citation"], ["stale"])


async def test_a_word_file_is_read_in_its_last_section(library: Library) -> None:
    await one(library, wire.DOCX, word("Cellars keep the zwetschge."))
    async with library.running():
        await reads_what_it_cites(library, "zwetschge", "section=2")


async def test_a_table_lost_in_a_word_file_is_named(library: Library) -> None:
    """Criterion 7."""
    source = await one(library, wire.DOCX, word("Cellars stay dark.", lost_table=True))
    rows = await library.world.rows("SELECT id FROM assets WHERE source_id = %s", source)
    lost = [{"anchor": "section=2", "reason": "unsupported"}]
    async with library.running():
        for params, missing in (
            ({}, lost),
            ({"range": "section=2"}, lost),
            ({"range": "section=1"}, []),
        ):
            body = checked(await library._get(f"/read/{rows[0][0]}", dict(params)))
            assert (body["status"], body["missing"]) == ("ok", missing)
        assert "Cellars stay dark." in (await library.read(str(rows[0][0])))["content"]


async def test_a_workbook_is_read_on_its_last_sheet(library: Library) -> None:
    await one(library, wire.XLSX, workbook("ladder"))
    async with library.running():
        await reads_what_it_cites(library, "ladder", "sheet=Barn!B3:B4")


async def test_a_pdf_is_read_over_the_pages_cited(library: Library) -> None:
    source = await one(library, tika_inputs.PDF, pdf("zwetschge"))
    async with library.running():
        hit = await reads_what_it_cites(library, "zwetschge", "page=2-3")
        await library.add(source, "item", tika_inputs.PDF, pdf("mulberry"))
        await library.index(source)
        await reads_what_it_cites(library, "mulberry", "page=2-3")
        old = await library.read_cited(hit)
        assert old["content"] == "Beta page text\n\nGamma page with zwetschge"
        assert (old["citation"], old["warnings"]) == (hit["citation"], ["stale"])


async def test_an_older_revision_is_read_at_each_of_its_places(library: Library) -> None:
    """The deck and the PDF at places named here, not by search."""
    source = await library.world.source()
    old = {
        "deck": await library.add(source, "deck", wire.PPTX, deck("Prune it", "Mention it")),
        "pdf": await library.add(source, "pdf", tika_inputs.PDF, pdf("one word")),
    }
    await library.index(source)
    await library.add(source, "deck", wire.PPTX, deck("Plant it", "Dig it"))
    await library.add(source, "pdf", tika_inputs.PDF, pdf("another"))
    await library.index(source)
    rows = await library.world.rows("SELECT external_id, id FROM assets")
    ids = {str(name): str(asset) for name, asset in rows}
    async with library.running():
        for name, place, before, after in (
            ("deck", "slide=3", "Work\n\nPrune it", "Work\n\nPlant it"),
            ("deck", "slide=3/notes", "Mention it", "Dig it"),
            ("pdf", "page=3", "Gamma page with one word", "Gamma page with another"),
        ):
            given = await library.read(ids[name], revision=old[name], range=place)
            assert (given["content"], given["warnings"]) == (before, ["stale"])
            now = await library.read(ids[name], range=place)
            assert (now["content"], now["warnings"]) == (after, [])


async def test_a_page_is_read_as_its_source_lines_and_as_its_text(library: Library) -> None:
    """``lines=`` gives the markup; the text that was found stands at those lines of the
    extracted page, and in the read without a range."""
    await one(library, "text/html", HTML)
    async with library.running():
        hit = await library.found("zwetschge")
        cited = hit["citation"]
        assert cited["anchor"] == "lines=2-4"
        given = await library.read_cited(hit)
        assert given["content"].encode() == b"".join(HTML.splitlines(keepends=True)[1:4])
        assert given["citation"] == cited
        assert "shut & barred" in hit["content"]
        assert hit["content"] not in given["content"]
        async with library.world.connect() as conn:
            record = await extraction_for(conn, UUID(cited["revision_id"]))
        assert record is not None
        document = await load_document(library.store, record)
        assert document is not None
        assert stands_at(document, parse_anchor(cited["anchor"]), hit["content"])
        whole = await library.read(hit["asset"], revision=cited["revision"])
        assert hit["content"] in whole["content"]
        assert "<b>" not in whole["content"]
        assert whole["citation"]["anchor"] is None
