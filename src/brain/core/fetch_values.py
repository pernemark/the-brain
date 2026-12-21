"""The fetch layer's values: :class:`HttpResponse`, :class:`Credential`, :class:`PinnedTarget`.

``docs/work/M04-1.md`` 1. A ``Credential`` holds a :class:`~brain.core.secret_refs.Secret` bound
to one origin; its ``repr`` and ``str`` show the origin only, it cannot be pickled, and the secret
is revealed only by a transport (:func:`authorization`) for a hop of that exact origin.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from typing import NoReturn

from brain.core import fetch_header_policy, fetch_policy
from brain.core.connector_errors import FetchRefused, InvalidValue
from brain.core.exact_types import is_exactly
from brain.core.secret_refs import Secret

MAX_REQUEST_BODY = 1024 * 1024
MAX_DNS_ADDRESSES = 32
_REVEALED = re.compile(r"[ -~]+")


@dataclass(frozen=True, repr=False)
class HttpResponse:
    """A response the layer checked: status 200 to 599, the final URL and the redirects followed
    (normal form), the headers that passed the text rules (lower-case names, received order, no
    ``Set-Cookie``) and how many were dropped, the media type and charset (or None), and the
    content, decoded and within the limit (empty for ``HEAD``)."""

    status: int
    url: str
    redirects: tuple[str, ...]
    headers: tuple[tuple[str, str], ...]
    dropped_headers: int
    media_type: str | None
    charset: str | None
    content: bytes

    def header(self, name: str) -> str | None:
        """The first value of ``name`` (any case), or None."""
        found = self.header_values(name)
        return found[0] if found else None

    def header_values(self, name: str) -> tuple[str, ...]:
        lowered = name.lower() if type(name) is str else ""
        return tuple(value for key, value in self.headers if key == lowered)

    def __repr__(self) -> str:
        return f"<HttpResponse {self.status} {len(self.content)} bytes>"

    def __str__(self) -> str:
        return self.__repr__()


@dataclass(frozen=True)
class PinnedTarget:
    """A host and port checked for this source, with the addresses its one resolution gave. A
    caller connects only to these addresses, by address, never by name again."""

    host: str
    port: int
    addresses: tuple[IPv4Address | IPv6Address, ...]

    def __post_init__(self) -> None:
        if (
            type(self.host) is not str
            or type(self.port) is not int
            or type(self.addresses) is not tuple
            or not self.addresses
            or not all(is_exactly(a, IPv4Address, IPv6Address) for a in self.addresses)
        ):
            raise InvalidValue("a pinned target needs a host, a port and addresses")


class Credential:
    """An ``Authorization`` value bound to one ``http`` or ``https`` origin. Built only with
    :meth:`bearer` or :meth:`basic`."""

    __slots__ = ("_kind", "_origin", "_secret", "_url", "_username")

    _kind: str
    _origin: str
    _secret: Secret
    _url: fetch_policy.Url
    _username: str | None

    def __init__(self) -> None:
        raise TypeError("build a Credential with Credential.bearer or Credential.basic")

    @classmethod
    def bearer(cls, origin: str, secret: Secret) -> Credential:
        return cls._build("bearer", origin, None, secret)

    @classmethod
    def basic(cls, origin: str, username: str, secret: Secret) -> Credential:
        if not fetch_header_policy.value_ok(username) or ":" in username:
            raise InvalidValue("the credential username is not allowed")
        return cls._build("basic", origin, username, secret)

    @classmethod
    def _build(cls, kind: str, origin: str, username: str | None, secret: Secret) -> Credential:
        if type(secret) is not Secret:
            raise InvalidValue("the credential secret must be a Secret")
        try:
            url = fetch_policy.parse_origin(origin)
        except FetchRefused:
            url = None
        if url is None:
            raise InvalidValue("the credential origin is not an http or https origin")
        credential = object.__new__(cls)
        for name, value in (
            ("_kind", kind),
            ("_origin", url.origin_text),
            ("_secret", secret),
            ("_url", url),
            ("_username", username),
        ):
            object.__setattr__(credential, name, value)
        return credential

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def origin_url(self) -> fetch_policy.Url:
        """The origin, parsed (for the layer's origin checks)."""
        return self._url

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("a Credential is read-only")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("a Credential is read-only")

    def __repr__(self) -> str:
        return f"<Credential {self._origin}>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a Credential cannot be pickled")

    def __copy__(self) -> NoReturn:
        raise TypeError("a Credential cannot be copied")

    def __deepcopy__(self, memo: object) -> NoReturn:
        raise TypeError("a Credential cannot be copied")


def authorization(credential: Credential) -> str:
    """The ``Authorization`` value: only a transport calls this, for a hop whose origin equals
    ``credential.origin``. A revealed secret (or the Basic pair) holding anything but visible
    ASCII and space is :class:`FetchRefused` (``credential``), raised outside the ``except``."""
    secret = credential._secret.reveal()
    username = credential._username
    ok = type(secret) is str and _REVEALED.fullmatch(secret) is not None
    if not ok:
        raise FetchRefused("credential")
    if credential._kind == "bearer":
        return f"Bearer {secret}"
    pair = f"{username}:{secret}".encode("ascii")
    return "Basic " + base64.b64encode(pair).decode("ascii")
