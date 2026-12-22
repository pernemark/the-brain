"""The ``html`` adapter (M07-3 decision 9): the tokeniser is ``html_tokens_calc`` and the
structure ``html_blocks``."""

from __future__ import annotations

from brain.extraction.document import Document
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.html_blocks import HtmlPage
from brain.extraction.html_tokens_calc import Tokens
from brain.extraction.line_blocks_calc import SLICE_BYTES
from brain.extraction.result import ExtractionFailure
from brain.extraction.slices import breathe
from brain.extraction.text_decode_policy import decode_text


class HtmlExtractor:
    name = "html"
    version = "1"
    family = "markup"
    media_types = frozenset({"text/html"})

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        text = decode_text(request.content)
        if text is None:
            return ExtractionFailure("corrupt")
        tokens = Tokens(text)
        page = HtmlPage(tokens)
        mark = 0
        for token in tokens:
            if not page.feed(token):
                break
            if token.end - mark >= SLICE_BYTES:
                mark = token.end
                await breathe()
        return page.finish()
