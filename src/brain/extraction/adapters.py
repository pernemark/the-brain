"""The extraction adapters of a deployment (the one place M07-3 to M07-6 add theirs)."""

from __future__ import annotations

from brain.config import Settings
from brain.extraction.extractor import Extractors


def production_extractors(settings: Settings) -> Extractors:
    """The adapters the worker extracts with. None yet: every revision gets ``no_extractor``
    until an adapter is added, and is extracted then."""
    del settings
    return Extractors(())
