"""The package surface (M07-1 criterion 11)."""

from __future__ import annotations

import brain.extraction as extraction
from brain.extraction import ExtractionError

DOCUMENTED = [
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


def test_all_is_the_documented_list() -> None:
    assert sorted(extraction.__all__) == sorted(DOCUMENTED)
    assert len(set(extraction.__all__)) == len(extraction.__all__)
    for name in extraction.__all__:
        assert hasattr(extraction, name)


def test_the_fake_is_not_in_the_package_root() -> None:
    assert not hasattr(extraction, "FakeExtractor")
    from brain.extraction.fake_extractor import FakeExtractor

    assert FakeExtractor.name == "fake"


def test_constants_have_the_documented_values() -> None:
    assert extraction.ELEMENT_KINDS == ("heading", "text", "table", "notes", "sheet")
    assert extraction.LAYOUTS == ("paged", "slides", "sections", "lines", "sheets")
    assert extraction.PART_FAILURE_REASONS == (
        "unreadable",
        "ocr_unreadable",
        "unsupported",
        "too_large",
        "no_text",
    )
    assert extraction.GUARD_REASONS == (
        "timeout",
        "extractor_error",
        "invalid_output",
        "output_too_large",
    )
    assert extraction.ADAPTER_REASONS + extraction.GUARD_REASONS == extraction.FAILURE_REASONS
    assert extraction.MAX_ELEMENTS == 200_000
    assert extraction.MAX_PART_FAILURES == 100_000
    assert extraction.MAX_DOCUMENT_CHARS == 32_000_000
    assert extraction.MAX_ELEMENT_CHARS == 1_000_000
    assert extraction.MAX_TABLE_CELLS == 1_000_000
    assert extraction.MAX_ENCODED_BYTES == 128 * 1024 * 1024


def test_every_error_class_derives_from_the_one_base() -> None:
    errors = [
        getattr(extraction, name)
        for name in extraction.__all__
        if isinstance(getattr(extraction, name), type)
        and issubclass(getattr(extraction, name), Exception)
    ]
    assert len(errors) == 9
    assert all(issubclass(error, ExtractionError) for error in errors)
