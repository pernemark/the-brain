"""The settings of the search index (``docs/work/M08-3.md`` 2, ``docs/work/M08-11.md`` 1 and 2).

``brain.config.Settings`` inherits :class:`SearchFields` (its configuration applies). The password
is never a setting: it is the secret file ``search_password``. ``http`` is for a loopback
host only, and never with a credential or a CA file. No setting turns certificate verification off.
A rejected value is never repeated in the error (``hide_input_in_errors``).
"""

from __future__ import annotations

import re
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Annotated, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from brain.core.fetch_config import no_bool_number

_ALIAS = re.compile(r"[a-z][a-z0-9-]{0,62}")
# Printable ASCII without the colon that ends the user name in Basic authentication.
_USERNAME = re.compile(r"[ -9;-~]{1,128}")
_BAD_URL = "search_url must be an http or https base URL without user, path, query or fragment"
_NEEDS_HTTPS = "search_url must be https unless its host is localhost or a loopback address"


def _is_loopback(host: str) -> bool:
    """``localhost`` or a literal of ``127.0.0.0/8`` or ``::1``. Never resolves a name."""
    if host == "localhost":
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if isinstance(address, IPv4Address):
        return address.is_loopback
    return address == IPv6Address("::1")


class SearchFields(BaseModel):
    """The ``BRAIN_SEARCH_*`` settings: the OpenSearch endpoint, the alias of the document index,
    the time-out of each request, the replicas of an index the service creates, and the user name
    and the CA file of an OpenSearch that needs them."""

    search_url: str = "http://127.0.0.1:9200"
    search_index: str = "brain-documents"
    search_timeout_seconds: Annotated[float, BeforeValidator(no_bool_number)] = Field(
        default=30.0, gt=0, le=300
    )
    search_index_replicas: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=1, ge=0, le=5
    )
    search_username: str | None = Field(default=None, repr=False)
    search_ca_file: Path | None = Field(default=None, repr=False)

    @field_validator("search_url")
    @classmethod
    def _url(cls, value: str) -> str:
        # Characters URL parsers disagree about: the client must see the host that is checked here.
        if not value.isascii() or any(c <= " " or c in "\\\x7f" for c in value):
            raise ValueError(_BAD_URL)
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
        if parts.scheme != "https" and not _is_loopback(parts.hostname):
            raise ValueError(_NEEDS_HTTPS)
        return value.rstrip("/")

    @field_validator("search_index")
    @classmethod
    def _index(cls, value: str) -> str:
        if _ALIAS.fullmatch(value) is None:
            raise ValueError("search_index is not a valid alias name")
        return value

    @field_validator("search_username")
    @classmethod
    def _username(cls, value: str | None) -> str | None:
        if value is not None and _USERNAME.fullmatch(value) is None:
            raise ValueError("search_username must be 1 to 128 printable ASCII characters, no ':'")
        return value

    @field_validator("search_ca_file")
    @classmethod
    def _ca_file(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("search_ca_file must be an absolute path")
        return value

    @model_validator(mode="after")
    def _https_with_credentials(self) -> Self:
        if urlsplit(self.search_url).scheme != "https":
            if self.search_username is not None:
                raise ValueError("search_username needs an https search_url")
            if self.search_ca_file is not None:
                raise ValueError("search_ca_file needs an https search_url")
        return self
