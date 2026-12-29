"""Who gets an older text over HTTP and over MCP (M10-17 criteria 1 and 3). Synthetic data only.

:func:`readers` puts the read API and the MCP server over what the rig of an engine test holds.
``before`` could read the item when the older text was its current one, ``after`` was let in with
the newer one. Every read goes by the route and by the tool in both protocol modes, and all three
have to give the same bytes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from brain.api.app import create_app
from brain.config import Settings
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.item_support import checked
from tests.api.read_support import WIDE_LIMITS
from tests.api.run_support import CountingAuthenticator, connections_to
from tests.core.engine_support import Rig
from tests.extraction.job_support import job
from tests.mcp.support import MODES, Mcp, mcp_over

BEFORE, AFTER = "before", "after"
NEVER = "a-revision-that-never-was"


@dataclass
class Readers:
    rig: Rig
    mcp: Mcp

    async def body(
        self, who: str, ext: str, revision: str | None = None, form: str | None = None
    ) -> bytes:
        """The one answer of the route and of the tool in both modes, for an item ``who`` sees."""
        asset = str((await self.rig.asset(ext))[0])
        named = {} if revision is None else {"revision": revision}
        named |= {} if form is None else {"form": form}
        bearer = self.mcp.bearer(who)
        direct = await self.mcp.direct(f"/read/{asset}", bearer, **named)
        assert direct.status_code == 200, direct.text
        checked(direct)
        for mode in MODES:
            told = await self.mcp.call("read", {"asset": asset, **named}, bearer, mode=mode)
            assert (told.error, told.text.encode()) == (False, direct.content), mode
        return direct.content

    async def text(
        self, who: str, ext: str, revision: str | None = None, form: str | None = None
    ) -> str:
        """The text ``who`` gets, which has to be given."""
        asset = str((await self.rig.asset(ext))[0])
        await self.body(who, ext, revision, form)
        named = {} if revision is None else {"revision": revision}
        named |= {} if form is None else {"form": form}
        found: dict[str, Any] = checked(
            await self.mcp.direct(f"/read/{asset}", self.mcp.bearer(who), **named)
        )
        assert found["status"] == "ok", found["status"]
        (result,) = found["results"]
        if revision is not None:
            assert result["citation"]["revision"] == revision
        return str(result["content"])

    async def only_for_before(self, ext: str, older: str, was: str, now: str) -> None:
        """The whole of criterion 1: ``older`` held ``was``, the current text holds ``now``."""
        await extract(self.rig)
        for who in (BEFORE, AFTER):
            current = await self.text(who, ext)
            assert now in current, who
            assert was not in current, who
        given = await self.text(BEFORE, ext, older)
        assert was in given
        assert now not in given
        refused = await self.body(AFTER, ext, older)
        assert was.encode() not in refused, "the new reader got the older text"
        assert refused == await self.body(AFTER, ext, NEVER)
        assert b'"status":"revision_unavailable"' in refused
        assert b'"results":[]' in refused
        # The extracted text is under the same rule (M10-20): the same bytes, and never the text.
        kept = await self.text(BEFORE, ext, older, "extracted")
        assert was in kept
        assert now not in kept
        for name in (older, NEVER):
            assert refused == await self.body(AFTER, ext, name, "extracted"), name


async def extract(rig: Rig) -> None:
    """The extract job over the current revisions, with the text adapters."""
    adapters = (TextExtractor(), CodeExtractor(), MarkdownExtractor(), HtmlExtractor())
    await extract_job.build_handler(rig.env, Extractors(adapters))(job(rig.source_id))


@asynccontextmanager
async def readers(
    rig: Rig, before: Collection[str], after: Collection[str]
) -> AsyncIterator[Readers]:
    """``before`` and ``after``: the principals of the two readers."""
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    app = create_app(
        Settings(**WIDE_LIMITS),
        {},
        authenticator=counting,
        mapping_provider=FakeMappingProvider(direct={BEFORE: list(before), AFTER: list(after)}),
        connections=connections_to(rig.url),
        store=rig.store,
    )
    async with mcp_over(app, fake, counting) as mcp:
        yield Readers(rig, mcp)
