"""The installation token mint's answer (``docs/work/M05-5.md`` decisions 6 and 7). Pure: no I/O.

Status, for the final response of the one ``POST``:

- 201: ``data``; 401: ``jwt``;
- 403 or 429 with ``x-ratelimit-remaining: 0`` or a ``retry-after``, and 429 alone:
  ``rate_limited``;
- any other 403, 404 and 422: ``installation``;
- 500, 502, 503 and 504: ``transient``; every other status (200 included): ``error``.

A 201 must be ``application/json`` (charset absent or ``utf-8``, else ``ApiError("content_type")``)
and decode (``json_policy``) to an object (else ``ApiError("json")``). Its ``token`` is exactly a
``str`` of 20 to 1024 characters of the RFC 6750 ``b64token`` form (else
``AppAuthFailed("token")``); its ``expires_at`` is exactly a ``str`` of the form
``YYYY-MM-DDTHH:MM:SSZ`` (ASCII digits only) that is a valid UTC time (else
``AppAuthFailed("expiry")``). Other fields are ignored, and no reference to the mapping is kept.

The token is kept until ``refresh_at = min(expires_at, minted_at + MAX_TOKEN_LIFETIME) -
REFRESH_MARGIN``; an ``expires_at`` less than ``REFRESH_MARGIN + 60`` seconds after ``minted_at``
is ``AppAuthFailed("expiry")``, so the provider never mints in a loop.

The one ``Secret`` of the answer is wrapped twice (``docs/work/M05-4.md`` decision 7): as
``Credential.bearer(<API origin>, ...)`` for the REST client and as ``Credential.basic(<web
origin>, "x-access-token", ...)`` for Git over HTTPS. Nothing here reveals it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from brain.connectors.github import json_policy
from brain.connectors.github.rest_errors import ApiError, AppAuthFailed
from brain.core.connector_api import Credential, Secret

GIT_USERNAME = "x-access-token"
MAX_TOKEN_LIFETIME = 3600
REFRESH_MARGIN = 300
MIN_LIFETIME = REFRESH_MARGIN + 60
MIN_TOKEN_LENGTH = 20
MAX_TOKEN_LENGTH = 1024
TRANSIENT_STATUSES = frozenset({500, 502, 503, 504})
INSTALLATION_STATUSES = frozenset({403, 404, 422})
_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*", re.ASCII)
_EXPIRY = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z", re.ASCII
)

MintOutcome = Literal["data", "jwt", "rate_limited", "installation", "transient", "error"]


@dataclass(frozen=True, repr=False)
class Minted:
    """A minted installation token as two credentials, and when to refresh it: ``credential``
    (bearer, for the API origin: the REST client's) and ``git_credential`` (basic
    ``x-access-token``, for the web origin of that API base: the Git mirror store's,
    ``docs/work/M05-4.md`` decision 7). Both wrap the one ``Secret`` of the 201 answer."""

    credential: Credential
    git_credential: Credential
    refresh_at: float

    def __repr__(self) -> str:
        return "<Minted>"


def outcome(status: int, *, remaining_zero: bool, retry_after_given: bool) -> MintOutcome:
    """The meaning of the mint's ``status`` (module docstring)."""
    if status == 201:
        return "data"
    if status == 401:
        return "jwt"
    if status == 429 or (status == 403 and (remaining_zero or retry_after_given)):
        return "rate_limited"
    if status in INSTALLATION_STATUSES:
        return "installation"
    if status in TRANSIENT_STATUSES:
        return "transient"
    return "error"


def token_ok(value: object) -> bool:
    """``value`` is exactly a ``str`` of the accepted token form."""
    return (
        type(value) is str
        and MIN_TOKEN_LENGTH <= len(value) <= MAX_TOKEN_LENGTH
        and _TOKEN.fullmatch(value) is not None
    )


def expiry(value: object) -> float | None:
    """``value`` as seconds since the epoch, or None when it is not an accepted ``expires_at``."""
    if type(value) is not str:
        return None
    found = _EXPIRY.fullmatch(value)
    if found is None:
        return None
    year, month, day, hour, minute, second = (int(part) for part in found.groups())
    try:
        moment = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except ValueError:
        return None
    return moment.timestamp()


def refresh_at(expires_at: float, minted_at: float) -> float:
    """When a token minted at ``minted_at`` and expiring at ``expires_at`` is replaced."""
    expires = min(expires_at, minted_at + MAX_TOKEN_LIFETIME)
    if expires - minted_at < MIN_LIFETIME:
        raise AppAuthFailed("expiry") from None
    return expires - REFRESH_MARGIN


def minted(
    *,
    media_type: str | None,
    charset: str | None,
    content: bytes,
    origin: str,
    web_origin: str,
    minted_at: float,
) -> Minted:
    """The checked 201 answer: the token bound to ``origin`` (API) and to ``web_origin`` (Git),
    and its ``refresh_at``."""
    if media_type != "application/json" or charset not in (None, "utf-8"):
        raise ApiError("content_type") from None
    data = json_policy.decode(content)
    if type(data) is not dict:
        raise ApiError("json") from None
    token = data.get("token")
    if not token_ok(token):
        raise AppAuthFailed("token") from None
    expires_at = expiry(data.get("expires_at"))
    if expires_at is None:
        raise AppAuthFailed("expiry") from None
    assert type(token) is str  # for the type checker: token_ok checked the exact type
    secret = Secret(token)
    return Minted(
        Credential.bearer(origin, secret),
        Credential.basic(web_origin, GIT_USERNAME, secret),
        refresh_at(expires_at, minted_at),
    )
