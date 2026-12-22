"""The ``text`` and ``code`` adapters (M07-3 decision 7): plain text, and source code and
structured text.

Both cut the text into blocks of lines; no XML or YAML is parsed. They are two adapters so that a
code-aware one can replace ``code`` without touching ``text``.
"""

from __future__ import annotations

from brain.extraction.document import Document
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.line_blocks_calc import Builder, PlainScanner, line_count
from brain.extraction.result import ExtractionFailure
from brain.extraction.slices import scan_lines
from brain.extraction.text_decode_policy import decode_text

_TEXT = frozenset({"text/plain", "text/csv"})
_CODE = frozenset(
    {
        "application/json",
        "application/xml",
        "text/xml",
        "application/yaml",
        "application/x-yaml",
        "text/yaml",
        "text/x-yaml",
        "application/toml",
        "text/css",
        "text/javascript",
        "application/javascript",
        "application/typescript",
        "text/x-python",
        "text/x-java-source",
        "text/x-java",
        "text/x-kotlin",
        "text/x-scala",
        "text/x-go",
        "text/x-rust",
        "text/x-c",
        "text/x-c++",
        "text/x-csharp",
        "text/x-sql",
        "application/sql",
        "text/x-shellscript",
    }
)


class _LineExtractor:
    version = "1"

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        text = decode_text(request.content)
        if text is None:
            return ExtractionFailure("corrupt")
        return await scan_lines(text, PlainScanner(Builder(line_count(text))))


class TextExtractor(_LineExtractor):
    name = "text"
    family = "text"
    media_types = _TEXT


class CodeExtractor(_LineExtractor):
    name = "code"
    family = "code"
    media_types = _CODE
