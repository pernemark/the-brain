"""The extraction adapters of a deployment (the one place M07-3 to M07-6 add theirs)."""

from __future__ import annotations

from brain.config import Settings
from brain.extraction.extractor import Extractors
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor


def production_extractors(settings: Settings) -> Extractors:
    """The adapters the worker extracts with: the first that takes a media type is its primary."""
    del settings
    return Extractors((TextExtractor(), CodeExtractor(), MarkdownExtractor(), HtmlExtractor()))
