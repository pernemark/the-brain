"""The extraction adapters of a deployment (the one place M07-3 to M07-6 add theirs)."""

from __future__ import annotations

import logging

from brain.config import Settings
from brain.extraction.docling_extractor import DoclingExtractor
from brain.extraction.extractor import Extractor, Extractors
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.office_client import OfficeServiceExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from brain.extraction.tika_extractor import TikaExtractor

_log = logging.getLogger(__name__)


def _office(endpoint: str | None) -> Extractor:
    """Office files: the service of M07-16, or, until M07-17 takes it away, a child of this
    process."""
    if endpoint is not None:
        return OfficeServiceExtractor(endpoint)
    _log.warning(
        "office files are read by a child of this process: office_extractor_endpoint is not set"
    )
    return DoclingExtractor()


def production_extractors(settings: Settings) -> Extractors:
    """The adapters the worker extracts with: the first that takes a media type is its primary.
    Tika is last, and only when ``tika_endpoint`` is set (M07-4)."""
    adapters: list[Extractor] = [
        TextExtractor(),
        CodeExtractor(),
        MarkdownExtractor(),
        HtmlExtractor(),
        _office(settings.office_extractor_endpoint),
    ]
    if settings.tika_endpoint is not None:
        adapters.append(TikaExtractor(settings.tika_endpoint))
    return Extractors(adapters)
