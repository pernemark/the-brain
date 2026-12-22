"""The ``markdown`` adapter (M07-3 decision 8). The scanner is ``markdown_calc``."""

from __future__ import annotations

from brain.extraction.document import Document
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.line_blocks_calc import Builder, line_count
from brain.extraction.markdown_calc import MarkdownScanner, has_front_matter
from brain.extraction.result import ExtractionFailure
from brain.extraction.slices import scan_lines
from brain.extraction.text_decode_policy import decode_text


class MarkdownExtractor:
    name = "markdown"
    version = "1"
    family = "markup"
    media_types = frozenset({"text/markdown", "text/x-markdown"})

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        text = decode_text(request.content)
        if text is None:
            return ExtractionFailure("corrupt")
        scanner = MarkdownScanner(Builder(line_count(text)), has_front_matter(text))
        return await scan_lines(text, scanner)
