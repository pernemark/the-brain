"""Extraction: the document model with anchors, the extractor adapter and its guard (M07-1), and
the stored records of revisions (M07-2, ``records``; ``extract_job`` is imported by name).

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
from brain.extraction.extractor import (
    ExtractionRequest,
    Extractor,
    Extractors,
    SelectedExtractor,
)
from brain.extraction.extractor_guard import run
from brain.extraction.records import (
    EXTRACTION_MEDIA_TYPE,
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
    "Document",
    "DocumentDecodeError",
    "DocumentTooLarge",
    "Element",
    "EncodedTooLarge",
    "ExtractionError",
    "ExtractionFailure",
    "ExtractionRequest",
    "ExtractionResult",
    "Extractor",
    "ExtractorSetupError",
    "Extractors",
    "InvalidAnchor",
    "InvalidDocument",
    "InvalidLimits",
    "InvalidRequest",
    "LineAnchor",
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
    "extraction_for",
    "load_document",
    "parse_anchor",
    "run",
    "section_paths",
]
