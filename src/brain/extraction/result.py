"""The outcome of one extraction: a document or a recorded failure, never an exception.

An :class:`ExtractionResult` pins the content hash of the exact bytes it came from (spec D1, D4)
and the name and version of the adapter. It holds no time, run id or other value that changes
between two extractions of the same bytes by the same adapter version (spec D6), so its canonical
encoding (:mod:`brain.extraction.document_codec`) is identical and stores once. The guard
(:mod:`brain.extraction.extractor_guard`) and the decoder are the only code that make results.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from brain.core.exact_types import is_exactly
from brain.extraction.anchors import PageAnchor
from brain.extraction.document import Document
from brain.extraction.document_policy import (
    FAILURE_REASONS,
    is_adapter_name,
    is_adapter_version,
    is_essence,
    is_hash,
)
from brain.extraction.errors import InvalidDocument
from brain.extraction.tika_policy import NAME as TIKA


@dataclass(frozen=True, slots=True)
class ExtractionFailure:
    """A whole blob that could not be extracted. ``reason`` is a fixed code of ``FAILURE_REASONS``
    and nothing else: no exception class, text or path is recorded."""

    reason: str

    def __post_init__(self) -> None:
        if type(self.reason) is not str or self.reason not in FAILURE_REASONS:
            raise InvalidDocument("failure reason is not valid")


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """What one adapter version made of the bytes with ``content_hash``."""

    content_hash: str
    media_type: str
    extractor: str
    extractor_version: str
    outcome: Document | ExtractionFailure

    def __post_init__(self) -> None:
        if not is_hash(self.content_hash):
            raise InvalidDocument("result content hash is not valid")
        if not is_essence(self.media_type):
            raise InvalidDocument("result media type is not valid")
        if not is_adapter_name(self.extractor) or not is_adapter_version(self.extractor_version):
            raise InvalidDocument("result extractor is not valid")
        if not is_exactly(self.outcome, Document, ExtractionFailure):
            raise InvalidDocument("result outcome is not valid")

    @property
    def pages_without_text(self) -> int | None:
        """How many pages of a paged document of the ``tika`` adapter gave no text, the ones that
        OCR did not read among them; ``None`` where nobody counts them (another adapter, another
        layout, a failure)."""
        document = self.outcome
        if self.extractor != TIKA or type(document) is not Document or document.layout != "paged":
            return None
        return sum(
            failure.anchor.last - failure.anchor.first + 1
            for failure in document.part_failures
            if failure.reason in ("no_text", "ocr_unreadable")
            and isinstance(failure.anchor, PageAnchor)
        )

    @property
    def ok(self) -> bool:
        """True if the outcome is a document."""
        return type(self.outcome) is Document

    @property
    def untrusted(self) -> Literal[True]:
        """Always true: extracted text is evidence, never instructions (spec D11)."""
        return True
