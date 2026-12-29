"""The instance key of a Confluence Cloud ``base_url`` (M06-14 decision 2), never of a gateway.

The rules of ``brain.connectors.confluence.instance``, copied: a connector imports no other.

The key is the lower-case ASCII host, then ``:port`` when the port is not the scheme's default
(``443`` for ``https``, ``80`` for ``http``), written without leading zeros, then the context path
without its trailing ``/``, each ``/`` written ``%2F`` and its other characters escaped by form B
of :mod:`brain.connectors.confluencecloud.principal_policy`. The scheme is not part of the key:
``http`` and ``https`` reach the same server. The key holds no ``/``, so it ends at the first ``/``
of an id.

Refused (:class:`InvalidValue`, fixed text that never holds the URL): a value that is not exactly a
``str``, a scheme other than ``http`` or ``https``, user information, a query or fragment (even an
empty one), a host that is not ASCII letters, digits, dots and hyphens, a port that is not 1 to
65535, a control, space or other separator anywhere, and a key over 128 characters.
"""

from __future__ import annotations

import re
import unicodedata
from types import MappingProxyType
from urllib.parse import urlsplit

from brain.connectors.confluencecloud.principal_policy import escape_b
from brain.core.connector_api import InvalidValue

MAX_INSTANCE_LENGTH = 128
_DEFAULT_PORTS = MappingProxyType({"http": 80, "https": 443})
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
_PORT = re.compile(r"[0-9]{1,5}")


def _refuse(message: str) -> InvalidValue:
    return InvalidValue(message)


def _no_blank(url: str) -> None:
    # urlsplit silently drops tabs and newlines; such a URL is refused, never repaired.
    for char in url:
        if unicodedata.category(char)[0] in ("C", "Z") or char.isspace():
            raise _refuse("the base URL holds a control, space or separator character")


def _host_and_port(netloc: str, scheme: str) -> str:
    if "@" in netloc:
        raise _refuse("the base URL holds user information")
    host, colon, port = netloc.partition(":")
    host = host.lower()
    if not host.isascii() or _HOST.fullmatch(host) is None or ".." in host:
        raise _refuse("the base URL host is not an ASCII host name")
    if not colon:
        return host
    if _PORT.fullmatch(port) is None or not 1 <= int(port) <= 65535:
        raise _refuse("the base URL port is not 1 to 65535")
    number = int(port)
    return host if number == _DEFAULT_PORTS[scheme] else f"{host}:{number}"


def instance_key(base_url: str) -> str:
    """The instance key of ``base_url``; raise :class:`InvalidValue` (fixed text) otherwise."""
    if type(base_url) is not str:
        raise _refuse("the base URL must be a string")
    _no_blank(base_url)
    if "?" in base_url or "#" in base_url:
        raise _refuse("the base URL holds a query or fragment")
    try:
        parts = urlsplit(base_url)
    except ValueError:
        raise _refuse("the base URL cannot be parsed") from None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not base_url[: len(scheme) + 3].lower().endswith("://"):
        raise _refuse("the base URL scheme must be http or https")
    key = _host_and_port(parts.netloc, scheme)
    path = parts.path.rstrip("/")
    if path:
        key += "%2F".join(escape_b(segment) for segment in path.split("/"))
    if len(key) > MAX_INSTANCE_LENGTH:
        raise _refuse("the instance key is longer than 128 characters")
    return key
