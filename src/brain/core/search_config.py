"""The settings of the search index (M08-3, ``docs/work/M08-3.md`` 2).

``brain.config.Settings`` inherits :class:`SearchFields` (its configuration applies). No credential,
CA file or client certificate is a setting: OpenSearch with its security plugin on is a follow-up.
A rejected value is never repeated in the error (``hide_input_in_errors``).
"""

from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, Field, field_validator

from brain.core.fetch_config import no_bool_number

_ALIAS = re.compile(r"[a-z][a-z0-9-]{0,62}")
_BAD_URL = "search_url must be an http or https base URL without user, path, query or fragment"


class SearchFields(BaseModel):
    """The ``BRAIN_SEARCH_*`` settings: the OpenSearch endpoint, the alias of the document index,
    the time-out of each request and the replicas of an index the service creates."""

    search_url: str = "http://127.0.0.1:9200"
    search_index: str = "brain-documents"
    search_timeout_seconds: Annotated[float, BeforeValidator(no_bool_number)] = Field(
        default=30.0, gt=0, le=300
    )
    search_index_replicas: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=1, ge=0, le=5
    )

    @field_validator("search_url")
    @classmethod
    def _url(cls, value: str) -> str:
        try:
            parts = urlsplit(value)
            _ = parts.port  # raises for a port that is not one
        except ValueError:
            raise ValueError(_BAD_URL) from None
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path not in ("", "/")
            or "?" in value
            or "#" in value
        ):
            raise ValueError(_BAD_URL)
        return value.rstrip("/")

    @field_validator("search_index")
    @classmethod
    def _index(cls, value: str) -> str:
        if _ALIAS.fullmatch(value) is None:
            raise ValueError("search_index is not a valid alias name")
        return value
