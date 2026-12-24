"""Extraction: the document model with anchors, the extractor adapter and its guard (M07-1), and
the stored records of revisions (M07-2, ``records``; ``extract_job`` is imported by name), and
verifiable excerpts at an anchor (M07-7, ``excerpt_calc`` and ``excerpts``).

``FakeExtractor`` is imported from ``brain.extraction.fake_extractor``, not from here.
"""

from __future__ import annotations

from brain.extraction.anchor_calc import anchor_text, parse_anchor, section_paths
from brain.extraction.anchors import (
    Anchor,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.document_codec import decode, encode
from brain.extraction.document_policy import (
    ADAPTER_REASONS,
    ELEMENT_KINDS,
    FAILURE_REASONS,
    FAMILIES,
    GUARD_REASONS,
    LAYOUTS,
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENT_CHARS,
    MAX_ELEMENTS,
    MAX_ENCODED_BYTES,
    MAX_PART_FAILURES,
    MAX_TABLE_CELLS,
    PART_FAILURE_REASONS,
)
from brain.extraction.errors import (
    DocumentDecodeError,
    DocumentTooLarge,
    EncodedTooLarge,
    ExtractionError,
    ExtractorSetupError,
    InvalidAnchor,
    InvalidDocument,
    InvalidLimits,
    InvalidRequest,
)
from brain.extraction.excerpt_calc import Excerpt, excerpt_at, stands_at
from brain.extraction.excerpts import (
    FoundExcerpt,
    NoExcerpt,
    NoExcerptReason,
    excerpt_for,
    text_for,
)
from brain.extraction.extractor import (
    ExtractionRequest,
    Extractor,
    Extractors,
    SelectedExtractor,
)
from brain.extraction.extractor_guard import run
from brain.extraction.records import (
    EXTRACTION_MEDIA_TYPE,
    Blobs,
    RevisionExtraction,
    extraction_for,
    load_document,
)
from brain.extraction.result import ExtractionFailure, ExtractionResult

__all__ = [
    "ADAPTER_REASONS",
    "ELEMENT_KINDS",
    "EXTRACTION_MEDIA_TYPE",
    "FAILURE_REASONS",
    "FAMILIES",
    "GUARD_REASONS",
    "LAYOUTS",
    "MAX_DOCUMENT_CHARS",
    "MAX_ELEMENTS",
    "MAX_ELEMENT_CHARS",
    "MAX_ENCODED_BYTES",
    "MAX_PART_FAILURES",
    "MAX_TABLE_CELLS",
    "PART_FAILURE_REASONS",
    "Anchor",
    "Blobs",
    "Document",
    "DocumentDecodeError",
    "DocumentTooLarge",
    "Element",
    "EncodedTooLarge",
    "Excerpt",
    "ExtractionError",
    "ExtractionFailure",
    "ExtractionRequest",
    "ExtractionResult",
    "Extractor",
    "ExtractorSetupError",
    "Extractors",
    "FoundExcerpt",
    "InvalidAnchor",
    "InvalidDocument",
    "InvalidLimits",
    "InvalidRequest",
    "LineAnchor",
    "NoExcerpt",
    "NoExcerptReason",
    "PageAnchor",
    "PartFailure",
    "RevisionExtraction",
    "SectionAnchor",
    "SelectedExtractor",
    "SheetAnchor",
    "SlideAnchor",
    "anchor_text",
    "decode",
    "encode",
    "excerpt_at",
    "excerpt_for",
    "extraction_for",
    "load_document",
    "parse_anchor",
    "run",
    "section_paths",
    "stands_at",
    "text_for",
]
