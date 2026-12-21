"""The one media-type rule of the core (pure: no I/O).

``brain.core.connector_fields`` (``FetchedItem.media_type``) and
``brain.core.content_store.validate_media_type`` both call :func:`is_media_type`, so the contract
can never accept a media type the content store refuses, or the other way round.
"""

from __future__ import annotations

import re
from typing import TypeGuard

MAX_MEDIA_TYPE_LENGTH = 255
# Printable ASCII (U+0021 to U+007E) with inner spaces, no leading or trailing space.
_MEDIA_TYPE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")


def is_media_type(value: object) -> TypeGuard[str]:
    """True if ``value`` is exactly a ``str`` of printable ASCII (inner spaces allowed, none
    leading or trailing), containing ``/``, at most 255 characters (``type/subtype`` with optional
    parameters). ``fullmatch``: a trailing newline is not accepted."""
    return (
        type(value) is str
        and len(value) <= MAX_MEDIA_TYPE_LENGTH
        and "/" in value
        and _MEDIA_TYPE.fullmatch(value) is not None
    )
