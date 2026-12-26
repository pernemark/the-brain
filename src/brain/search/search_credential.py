"""The OpenSearch credential (``docs/work/M08-11.md`` 4): the only code that reads its password.

It is read once per client from its secret file, held as ``SecretStr``, and leaves as the
``Authorization`` header of requests to the ``https`` origin of ``search_url`` alone.
"""

from __future__ import annotations

import base64
from collections.abc import Generator

import httpx
from pydantic import SecretStr

import brain.core.h11_patterns  # noqa: F401
from brain.config import Settings, read_secret

SEARCH_PASSWORD_SECRET = "search_password"  # the file's name, in `PLATFORM_SECRET_NAMES`


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


class BasicCredential(httpx.Auth):
    """Basic authentication for one ``https`` origin; any other request goes without it."""

    def __init__(self, url: str, username: str, password: SecretStr) -> None:
        self._origin = _origin(httpx.URL(url))
        self._username = username
        self._password = password

    def __repr__(self) -> str:
        return "<BasicCredential>"

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if self._origin[0] == "https" and _origin(request.url) == self._origin:
            pair = f"{self._username}:{self._password.get_secret_value()}".encode()
            request.headers["Authorization"] = "Basic " + base64.b64encode(pair).decode("ascii")
        yield request


def credential(settings: Settings) -> BasicCredential | None:
    """The credential of ``settings``, or ``None`` without a user name. Raises ``MissingSecret``,
    naming the file only, when the password file is missing, unreadable or empty."""
    if settings.search_username is None:
        return None
    password = read_secret(SEARCH_PASSWORD_SECRET, settings)
    return BasicCredential(settings.search_url, settings.search_username, password)
