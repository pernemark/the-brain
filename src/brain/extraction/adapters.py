"""The extraction adapters of a deployment (the one place M07-3 to M07-6 add theirs)."""

from __future__ import annotations

import logging

from brain.config import Settings
from brain.extraction.extractor import Extractor, Extractors
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.office_client import OfficeServiceExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from brain.extraction.tika_extractor import TikaExtractor

_log = logging.getLogger(__name__)


def production_extractors(settings: Settings) -> Extractors:
    """The adapters the worker extracts with: the first that takes a media type is its primary.
    Office files are read by the service of M07-16, only when ``office_extractor_endpoint`` is set
    (M07-17: the worker starts no child). Tika is last, and only when ``tika_endpoint`` is set
    (M07-4)."""
    adapters: list[Extractor] = [
        TextExtractor(),
        CodeExtractor(),
        MarkdownExtractor(),
        HtmlExtractor(),
    ]
    if settings.office_extractor_endpoint is not None:
        adapters.append(OfficeServiceExtractor(settings.office_extractor_endpoint))
    else:
        _log.warning(
            "office_extractor_endpoint is not set: docx and pptx go to Tika, xlsx is not read"
            if settings.tika_endpoint is not None
            else "office files are not read: office_extractor_endpoint is not set"
        )
    if settings.tika_endpoint is not None:
        adapters.append(TikaExtractor(settings.tika_endpoint))
    return Extractors(adapters)
