"""Errors of the connector contract (re-exported by ``brain.core.connector_api``).

Every message is fixed text: none carries a principal, a secret, content or a source value.
A connector that wraps a library error raises one of these ``from None``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import ClassVar


class InvalidValue(ValueError):
    """A value type of the contract was built with an invalid field (a connector bug)."""


class ConnectorError(Exception):
    """The connector could not complete the call. The engine records a failure; nothing is
    granted, stored as current or deleted because of it."""


class ItemDenied(ConnectorError):
    """The platform's own credential may not read the item at the source."""


class ItemGone(ConnectorError):
    """The item does not exist at the source (deleted, or never existed)."""


class PermissionUnknown(ConnectorError):
    """The connector cannot establish the item's permission evidence. Unknown evidence is never
    access (spec D5): there is no fallback, default or ``public`` in its place."""


_SETTING = re.compile(r"[a-z][a-z0-9_]{0,63}")


class SettingsRefused(ConnectorError):
    """The source cannot be read with these settings, whether by their form or because they name
    something that the source does not have (``docs/work/M12-124.md``). Trying again without
    another setting does not help. A secret, a rate limit, a refused sign-in, a refused address
    and a root that is not there are not this error.

    ``setting`` is the name of the setting, from a fixed table in the connector's code, or None:
    never a key that the connector found and does not know, never a value. The constructor never
    raises for it: exactly a ``str`` that matches ``[a-z][a-z0-9_]{0,63}`` is kept, anything else
    becomes None. ``message`` is fixed text of the connector.
    """

    def __init__(self, message: str, setting: object = None) -> None:
        super().__init__(message)
        self.setting: str | None = None
        if type(setting) is str and _SETTING.fullmatch(setting) is not None:
            self.setting = setting


class PermissionSettingsRefused(PermissionUnknown, SettingsRefused):
    """:class:`SettingsRefused` from ``permissions`` or ``permissions_of`` of a connector that
    answers an error of these calls with :class:`PermissionUnknown`: the evidence stays unknown,
    and the caller still sees that the settings are the reason."""


MAX_RETRY_AFTER = 86_400


class RateLimited(ConnectorError):
    """A limit on the source as a whole (the connector's credential or request budget) ended the
    call. It says nothing about any item. A limit on one part of the source that the others do not
    share, such as one host of a web crawl, is not this error (``docs/work/M12-20.md`` 1, 2).

    ``retry_after`` is the whole seconds from now until a retry can work, or None when the source
    gives no time: seconds and not a time of day, because the source's clock may be wrong. The
    constructor never raises, so a bad header never turns a limit into another error: exactly an
    ``int`` is brought into 0 to 86,400, anything else becomes None. The text is fixed.
    """

    def __init__(self, retry_after: object = None) -> None:
        super().__init__("the source's rate limit is reached")
        self.retry_after: int | None = None
        if type(retry_after) is int:  # no bool and no subclass, whose comparisons could lie
            self.retry_after = min(max(retry_after, 0), MAX_RETRY_AFTER)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.retry_after,))


class KnownItemsUnavailable(ConnectorError):
    """The view of the source's known items cannot answer (no view, a database error, or a view
    used after its connector call). A connector treats it as "no knowledge": no deletion and no
    evidence from the view (``brain.core.connector_known``)."""

    def __init__(self) -> None:
        super().__init__("the known items are not available")

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), ())


class LocalRootRefused(ConnectorError):
    """A local path is not under the operator's local roots (``BRAIN_LOCAL_ROOTS``), or is not in
    canonical form (``brain.core.local_roots``). The text is fixed: no path and no root."""

    def __init__(self) -> None:
        super().__init__("the local path is not under an allowed local root")

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), ())


class SecretUnavailable(ConnectorError):
    """A secret reference is missing, not a valid secret name, unreadable or empty."""


class ContractViolation(ConnectorError):
    """A connector returned something the contract forbids (a principal outside its namespaces,
    another item's ref). The result is discarded; nothing from it is used."""


@dataclass(frozen=True)
class SeenItem:
    """Under which name a refused item was read (``ItemTooLarge.seen``, M12-117): what the source
    gave in the call that ended in the error.

    It is content: no field is in the ``repr``, and it goes into no message, log record, metric or
    run error. The constructor checks nothing, so a bad value never turns a refused size into
    another error: the core checks every field when it builds the value again
    (``brain.core.connector_seen``) and drops one that does not hold as a whole.
    """

    external_id: str = field(repr=False)
    path: str = field(repr=False)
    source_revision: str = field(repr=False)
    title: str = field(repr=False)
    canonical_url: str = field(repr=False)


class ItemTooLarge(ContractViolation):
    """The item's content is larger than the source's ``max_item_bytes``. The engine records the
    item ``skipped`` (reason ``max_item_bytes``) by its type, never by reading the message.

    A connector may raise it from ``fetch`` before reading the whole content (from a size the
    source reports); the core raises its own, with fixed text, in either case. From any other
    method it is a plain :class:`ContractViolation` with fixed text.

    ``seen`` is optional (M12-117): the name the item was read under in this call, never one from a
    listing, from the ref or from an earlier call. None, the default, says nothing.
    """

    def __init__(self, *args: object, seen: SeenItem | None = None) -> None:
        super().__init__(*args)
        self.seen = seen


class RegistryError(Exception):
    """A connector type could not be registered or looked up."""


# The fetch layer's reasons (``docs/work/M04-1.md`` 1, 13): each error's text is the table's,
# never a URL, host, address, header, credential or response byte. Read-only.
REFUSED_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "url": "the URL is not allowed",
        "scheme": "the URL scheme is not allowed",
        "host": "the URL host is not allowed",
        "port": "the URL port is not allowed",
        "address": "the network address is not allowed",
        "method": "the HTTP method is not allowed",
        "request_header": "a request header is not allowed",
        "credential": "the credential may not be sent",
        "redirect_limit": "too many redirects",
        "redirect_loop": "a redirect loop",
        "redirect_downgrade": "a redirect from https to http",
        "redirect_url": "the redirect target is not allowed",
        "no_network": "this source has no network access",
    }
)
FAILED_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "dns": "the host name could not be resolved",
        "connect": "the connection failed",
        "tls": "the TLS handshake or certificate check failed",
        "timeout": "the request timed out",
        "protocol": "the HTTP exchange failed",
        "headers_too_large": "the response headers are too large",
        "content_type": "the response content type is not accepted",
        "encoding": "the response content encoding is not supported or corrupt",
    }
)
TOO_LARGE_REASONS: Mapping[str, str] = MappingProxyType(
    {"too_large": "the response is larger than the limit"}
)


class _FetchError(ConnectorError):
    """A fetch error: ``reason`` is a key of the class's table and the text is its value."""

    table: ClassVar[Mapping[str, str]] = MappingProxyType({})

    def __init__(self, reason: str) -> None:
        if type(reason) is not str or reason not in self.table:
            raise ValueError("unknown fetch error reason")
        super().__init__(self.table[reason])
        self.reason = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason,))


class FetchRefused(_FetchError):
    """The fetch layer's policy refused the request or one of its redirects (nothing was sent
    to the refused target)."""

    table = REFUSED_REASONS


class FetchFailed(_FetchError):
    """The HTTP exchange failed (name resolution, connection, TLS, time-out, framing, limits)."""

    table = FAILED_REASONS


class ResponseTooLarge(FetchFailed):
    """The response is larger than the call's limit. Not an :class:`ItemTooLarge`: a connector
    maps it to ``ItemTooLarge`` in ``fetch`` only (``docs/work/README.md`` rule 15)."""

    table = TOO_LARGE_REASONS

    def __init__(self, reason: str = "too_large") -> None:
        super().__init__(reason)


# The Git mirror store's reasons (``docs/work/M05-7.md`` decision 10). Read-only; the text never
# carries a key, URL, host, path, ref, object id or a byte of Git's output.
MIRROR_FAILED_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "unavailable": "the Git mirror store is not available",
        "git": "the Git operation failed",
        "denied": "the Git remote refused access",
        "not_found": "the Git repository or object was not found",
        "integrity": "the received Git data failed an integrity check",
        "busy": "the Git mirror is busy",
        "storage": "the Git mirror storage is not usable",
        "too_many": "the Git result has too many entries",
        "bad_object": "the Git object is not of the expected type",
        "unrelated": "the fetched Git history is unrelated to the mirror",
    }
)


class MirrorFailed(_FetchError):
    """A Git mirror operation failed; ``reason`` is a key of :data:`MIRROR_FAILED_REASONS`."""

    table = MIRROR_FAILED_REASONS
