"""The extractor adapter interface and the selection of adapters by media type.

One adapter per format family implements :class:`Extractor`: it reads the bytes of a request and
gives a :class:`~brain.extraction.document.Document` or an
:class:`~brain.extraction.result.ExtractionFailure`. An adapter is never called directly; every call
goes through :func:`brain.extraction.extractor_guard.run`. :class:`Extractors` reads each adapter's
attributes once, inside a guard, and answers which adapters can take a media type, in the order
given: the first is the primary, the rest are fallbacks (M07-4).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from brain.core.content_store import hash_bytes
from brain.core.exact_types import is_exactly
from brain.core.media_types import is_media_type
from brain.extraction.document import Document
from brain.extraction.document_policy import (
    FAMILIES,
    essence_of,
    is_adapter_name,
    is_adapter_version,
    is_essence,
)
from brain.extraction.errors import ExtractorSetupError, InvalidRequest
from brain.extraction.result import ExtractionFailure


@dataclass(frozen=True, slots=True)
class ExtractionRequest:
    """The bytes to extract and their media type. ``content_hash`` is the SHA-256 of ``content``,
    computed here and never supplied."""

    content: bytes = field(repr=False)
    media_type: str
    content_hash: str = field(init=False)

    def __post_init__(self) -> None:
        if not is_exactly(self.content, bytes):
            raise InvalidRequest("content must be bytes")
        if not is_media_type(self.media_type) or essence_of(self.media_type) is None:
            raise InvalidRequest("media type is not valid")
        object.__setattr__(self, "content_hash", hash_bytes(self.content))

    @property
    def essence(self) -> str:
        """The lower-case ``type/subtype`` without parameters."""
        essence = essence_of(self.media_type)
        assert essence is not None
        return essence


class Extractor(Protocol):
    """An extraction adapter for one format family."""

    @property
    def name(self) -> str:
        """``[a-z][a-z0-9_-]{0,31}``."""
        ...

    @property
    def version(self) -> str:
        """Printable ASCII, 1 to 64 characters; changes when the output can change."""
        ...

    @property
    def family(self) -> str:
        """One of ``FAMILIES``."""
        ...

    @property
    def media_types(self) -> frozenset[str]:
        """The essences (``type/subtype``, lower case) the adapter takes."""
        ...

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure: ...


@dataclass(frozen=True, slots=True)
class SelectedExtractor:
    """An adapter with the attributes read from it once at selection. The guard stamps results
    with these values, never with anything the adapter returns."""

    adapter: Extractor
    name: str
    version: str
    family: str
    media_types: frozenset[str]


_BAD_SETUP = "extractor adapter is not valid"


def _read(adapter: Extractor) -> SelectedExtractor | None:
    try:
        name = adapter.name
        version = adapter.version
        family = adapter.family
        media_types = adapter.media_types
        extract = adapter.extract
    except Exception:
        return None
    valid = (
        is_adapter_name(name)
        and is_adapter_version(version)
        and is_exactly(family, str)
        and family in FAMILIES
        and is_exactly(media_types, frozenset)
        and all(is_essence(item) for item in media_types)
        and callable(extract)
    )
    if not valid:
        return None
    return SelectedExtractor(adapter, name, version, family, frozenset(media_types))


class Extractors:
    """The adapters of a deployment, by media type. Two adapters never share a name."""

    def __init__(self, adapters: Sequence[Extractor]) -> None:
        if not is_exactly(adapters, tuple, list):
            raise ExtractorSetupError(_BAD_SETUP)
        selected: list[SelectedExtractor] = []
        for adapter in adapters:
            info = _read(adapter)
            if info is None or any(info.name == other.name for other in selected):
                raise ExtractorSetupError(_BAD_SETUP)
            selected.append(info)
        self._selected = tuple(selected)

    def candidates(self, media_type: str) -> tuple[SelectedExtractor, ...]:
        """The adapters that take the essence of ``media_type``, in the order given; empty if
        there are none or the media type is not valid."""
        essence = essence_of(media_type)
        if essence is None:
            return ()
        return tuple(info for info in self._selected if essence in info.media_types)
