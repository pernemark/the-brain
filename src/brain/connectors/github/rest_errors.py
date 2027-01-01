"""The errors of the GitHub REST client (``docs/work/M05-2.md`` decision 12).

Each is a ``ConnectorError`` with fixed text from this module ("Connector items" rule 7):
no message, ``args`` or ``repr`` ever holds a URL, a path segment, a login, a token, a header
value or a body byte. The client raises them outside any ``except`` block and ``from None``, so
none is chained to an error that could hold one.

The fetch layer's ``FetchRefused``, ``FetchFailed`` and ``ResponseTooLarge`` are not wrapped:
they already carry fixed text and propagate unchanged. A rate limit is the contract's own
``RateLimited`` (``docs/work/M05-21.md`` decision 6), which holds only the seconds to wait.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    RateLimited,
    SettingsRefused,
)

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


# The reasons that are not about the settings: a part of a request, a credential bound to another
# origin, and a private key that cannot be used (a secret).
_CALL_REASONS = frozenset({"path", "query", "credential", "private_key"})
# The setting each refusal of the settings is about, or None where it names none.
_REFUSED_SETTINGS: Mapping[str, str | None] = MappingProxyType(
    {
        "api_url": "api_url",
        "host": "api_url",  # the web host is derived from it
        "settings": None,
        "anonymous_public": "anonymous_public",
        "organisations": "organisations",
        "auth": None,  # several settings together
        "app_id": "app_id",
        "installation_id": "installation_id",
    }
)


class ConfigInvalid(_Reasoned, SettingsRefused):
    """The source settings are outside the rules."""

    table = MappingProxyType({key: CONFIG_REASONS[key] for key in _REFUSED_SETTINGS})

    def __init__(self, reason: str, setting: object = None) -> None:
        super().__init__(reason)
        if setting is None:
            setting = _REFUSED_SETTINGS[reason]
        SettingsRefused.__init__(self, self.table[reason], setting)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason, self.setting))


class CallInvalid(_Reasoned):
    """A request part (path segment, query), the provider's credential (bound to another origin
    than the API's) or the App's private key is outside the rules."""

    table = MappingProxyType({key: CONFIG_REASONS[key] for key in _CALL_REASONS})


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
    if isinstance(error, RateLimited):
        return "rate_limited"
    reason = getattr(error, "reason", None)
    return reason if type(reason) is str and reason.isidentifier() else "error"
