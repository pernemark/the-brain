"""The errors of the GitHub REST client (``docs/work/M05-2.md`` decision 12).

Each is a ``ConnectorError`` with fixed text from this module ("Connector items" rule 7):
no message, ``args`` or ``repr`` ever holds a URL, a path segment, a login, a token, a header
value or a body byte. The client raises them outside any ``except`` block and ``from None``, so
none is chained to an error that could hold one.

The fetch layer's ``FetchRefused``, ``FetchFailed`` and ``ResponseTooLarge`` are not wrapped:
they already carry fixed text and propagate unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from brain.core.connector_api import ConnectorError, ItemDenied, ItemGone

MAX_RETRY_AFTER = 86_400

CONFIG_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "api_url": "the GitHub api_url setting is not allowed",
        "path": "a GitHub API path segment is not allowed",
        "query": "a GitHub API query parameter is not allowed",
        "credential": "the GitHub credential is not bound to the configured API origin",
        "settings": "the GitHub source settings hold a key that is not allowed",
        "anonymous_public": "the GitHub anonymous_public setting is not exactly true or false",
        "organisations": "the GitHub organisations setting is not allowed",
        "host": "the GitHub web host derived from api_url is not allowed",
        "auth": "the GitHub source must configure token_ref, or app_id, installation_id and "
        "private_key_ref, and not both",
        "app_id": "the GitHub app_id setting is not an integer in range",
        "installation_id": "the GitHub installation_id setting is not an integer in range",
        "private_key": "the GitHub App private key is not an unencrypted RSA key that is accepted",
    }
)
API_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "redirect": "the GitHub API answered from outside the configured API base",
        "content_type": "the GitHub API answered with a content type other than JSON",
        "json": "the GitHub API answered with JSON that is not accepted",
        "status": "the GitHub API answered with an unexpected status",
    }
)
APP_AUTH_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "jwt": "the GitHub API refused the GitHub App's signed token",
        "installation": "the GitHub API refused the configured GitHub App installation",
        "token": "the GitHub API answered with an installation token that is not accepted",
        "expiry": "the GitHub API answered with an installation token expiry that is not accepted",
    }
)
AUTH_FAILED = "the GitHub API refused the configured credential"
RATE_LIMITED = "the GitHub API rate limit is exhausted; try again later"
API_UNAVAILABLE = "the GitHub API is unavailable"
# The texts of the contract's ``ItemDenied`` and ``ItemGone`` when the client raises them.
DENIED = "the GitHub API denies the configured credential this resource"
GONE = "the GitHub resource does not exist"


class _Reasoned(ConnectorError):
    """An error whose ``reason`` is a key of ``table`` and whose text is its value."""

    table: Mapping[str, str] = MappingProxyType({})

    def __init__(self, reason: str) -> None:
        if type(reason) is not str or reason not in self.table:
            raise ValueError("unknown GitHub client error reason")
        super().__init__(self.table[reason])
        self.reason = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason,))


class ConfigInvalid(_Reasoned):
    """A setting (``api_url``), a request part (path segment, query) or the provider's credential
    (bound to another origin than the API's) is outside the rules."""

    table = CONFIG_REASONS


class ApiError(_Reasoned):
    """The API answered with something the client does not use as data."""

    table = API_REASONS


class AppAuthFailed(_Reasoned):
    """Minting a GitHub App installation token failed (``docs/work/M05-5.md`` decisions 6 and 9):
    the JWT or the installation was refused, or the answer's token or expiry is not accepted."""

    table = APP_AUTH_REASONS


class AuthFailed(ConnectorError):
    """The API refused the credential twice (401, after one credential refresh)."""

    reason = "auth"

    def __init__(self) -> None:
        super().__init__(AUTH_FAILED)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), ())


class ApiUnavailable(ConnectorError):
    """The API answered 500, 502, 503 or 504 after the bounded retries."""

    reason = "unavailable"

    def __init__(self) -> None:
        super().__init__(API_UNAVAILABLE)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), ())


class RateLimited(ConnectorError):
    """A rate limit asks for a longer wait than the client sleeps (or for a fourth wait).
    ``retry_after`` is the wait the API asked for, in whole seconds, at most a day."""

    reason = "rate_limited"

    def __init__(self, retry_after: int) -> None:
        if type(retry_after) is not int or not 0 <= retry_after <= MAX_RETRY_AFTER:
            raise ValueError("retry_after must be an int of seconds within a day")
        super().__init__(RATE_LIMITED)
        self.retry_after = retry_after

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.retry_after,))


def failure(kind: str) -> ConnectorError:
    """The error for a ``status_policy`` outcome that is not data (after the client's retries)."""
    if kind == "auth":
        return AuthFailed()
    if kind == "denied":
        return ItemDenied(DENIED)
    if kind == "gone":
        return ItemGone(GONE)
    if kind == "transient":
        return ApiUnavailable()
    return ApiError("status")


def log_reason(error: ConnectorError) -> str:
    """A fixed word for a log record: the error's table reason, or its kind."""
    if isinstance(error, ItemDenied):
        return "denied"
    if isinstance(error, ItemGone):
        return "gone"
    reason = getattr(error, "reason", None)
    return reason if type(reason) is str and reason.isidentifier() else "error"
