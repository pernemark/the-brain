"""Errors of the extraction package.

Every error carries fixed text only: never element text, a heading, a cell, a sheet name, a media
type, a hash, an adapter's name or version, or the text of an exception that caused it.
"""

from __future__ import annotations


class ExtractionError(Exception):
    """Base of every error this package raises."""


class InvalidAnchor(ExtractionError):
    """An anchor value or an anchor text is not valid."""


class InvalidDocument(ExtractionError):
    """An element, a part failure, a document or a result is not valid."""


class DocumentTooLarge(InvalidDocument):
    """A document is over one of its size bounds (elements, part failures, characters)."""


class InvalidRequest(ExtractionError):
    """An extraction request is not valid."""


class InvalidLimits(ExtractionError):
    """The guard was given an invalid selection, request or limit."""


class DocumentDecodeError(ExtractionError):
    """Bytes are not the canonical encoding of a valid extraction result."""


class EncodedTooLarge(DocumentDecodeError):
    """The encoding is over its size bound, or holds a document over a size bound."""


class ExtractorSetupError(ExtractionError):
    """An adapter's attributes could not be read or are not valid."""


class ExtractorUnavailable(ExtractionError):
    """The service behind an adapter cannot be used now (M07-4 decision 4). Not a property of the
    content: the guard passes it through unrecorded. The job sets the revision aside, and fails, to
    be retried, only while the outage is young (M07-10)."""

    def __init__(self) -> None:
        super().__init__("ExtractorUnavailable: the extraction service is unavailable")
