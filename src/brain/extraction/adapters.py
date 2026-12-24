"""The extraction adapters of a deployment (the one place M07-3 to M07-6 add theirs)."""

from __future__ import annotations

from brain.config import Settings
from brain.extraction.docling_extractor import DoclingExtractor
from brain.extraction.extractor import Extractor, Extractors
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from brain.extraction.tika_extractor import TikaExtractor


def production_extractors(settings: Settings) -> Extractors:
    """The adapters the worker extracts with: the first that takes a media type is its primary.
    Tika is last, and only when ``tika_endpoint`` is set (M07-4)."""
    adapters: list[Extractor] = [
        TextExtractor(),
        CodeExtractor(),
        MarkdownExtractor(),
        HtmlExtractor(),
        DoclingExtractor(),
    ]
    if settings.tika_endpoint is not None:
        adapters.append(TikaExtractor(settings.tika_endpoint))
    return Extractors(adapters)
