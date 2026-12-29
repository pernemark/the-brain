"""Every anchor and passage that ``GET /search`` gives is read back by ``GET /read`` with
``form=extracted`` and holds the passage character for character (M10-20 criterion 3). Real
PostgreSQL, S3, OpenSearch and Zoekt, the real extractors. Every word is invented."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core.engine_env import Env
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from tests.api.test_read_end_to_end import Library
from tests.core.conftest import S3Env
from tests.extraction.job_support import job
from tests.search.combined_support import Both
from tests.search.conftest import both, world, zoekt

__all__ = ["both", "world", "zoekt"]
pytestmark = pytest.mark.anyio

PARTS = 6
FILLER = " ".join(f"filler{n}" for n in range(300))


def words(kind: str) -> list[str]:
    return [f"{kind}quince{n}" for n in range(PARTS)]


def markdown(word: str) -> str:
    return (
        f"## Part *of* {word}\n\n\n\nKeep the **{word}** cool\nand dry.\n\n\n```\nprune({word})\n\n"
        f"store()\n```\n\n- sort {word}\n- box them\n\n| crate | kind |\n|---|---|\n| 4 | {word} "
        f"|\n\n{FILLER}\n\n"
    )


def html(word: str) -> str:
    return (
        f"<h2>Part <em>of</em> {word}</h2>\n<p>Keep the <b>{word}</b> &amp; its\nstalk &lt;dry&gt;."
        f"</p>\n<ul>\n<li>sort {word}</li>\n</ul>\n<p>{FILLER}</p>\n"
    )


def plain(word: str) -> str:
    return f"Keep the {word} cool\n\n\n  and dry.\n{FILLER}\n\n"


def source(word: str) -> str:
    return f"def keep_{word}(crate):\n    crate.cool('{word}')\n\n\n    # {FILLER}\n\n"


FILES = {
    "notes.md": ("text/markdown", markdown, "m"),
    "page.html": ("text/html", html, "h"),
    "notes.txt": ("text/plain", plain, "p"),
    "tool.py": ("text/x-python", source, "c"),
}


class TextLibrary(Library):
    async def index(self, source: UUID) -> None:
        env = Env(Settings(), self.world.connect, self.store, lambda: datetime.now(UTC))
        adapters = (TextExtractor(), CodeExtractor(), MarkdownExtractor(), HtmlExtractor())
        await extract_job.build_handler(env, Extractors(adapters))(job(source))
        await self.both.index(source)


async def test_every_passage_of_search_is_in_the_extracted_text_where_it_is_cited(
    both: Both, s3_env: S3Env, tmp_path: Path
) -> None:
    secrets = tmp_path / "app-secrets"
    secrets.mkdir()
    library = TextLibrary(both, s3_env, secrets)
    origin = await both.code.source()
    for name, (media_type, part, kind) in FILES.items():
        content = "".join(part(word) for word in words(kind))
        if name == "page.html":
            content = f"<html><body>\n{content}</body></html>\n"
        await library.add(origin, name, media_type, content.encode())
    await library.index(origin)

    async with library.running():
        for name, (_, _, kind) in FILES.items():
            anchors = []
            for word in words(kind):
                hit = await library.found(word)
                cited = hit["citation"]
                given = await library.read(
                    hit["asset"],
                    revision=cited["revision"],
                    range=cited["anchor"],
                    form="extracted",
                )
                assert hit["content"] in given["content"], (name, word)
                anchors.append(cited["anchor"])
            assert len(set(anchors)) >= PARTS - 1, (name, anchors)  # several chunks
