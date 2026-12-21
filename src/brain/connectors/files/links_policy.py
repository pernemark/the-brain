"""The citation link of a file (pure; ``docs/work/M04-6.md`` decision 4, criteria 2 and 15).

``base_url`` is an operator-configured web view of the share: an absolute ``http``/``https`` URL
in normal form (``docs/work/README.md`` "Connector items" rule 12) ending in ``/``. An item's
``canonical_url`` is ``base_url`` followed by its escaped path, each segment percent-encoded as
UTF-8 with only the RFC 3986 unreserved characters kept. There is never a ``file:`` link. A link
longer than the contract's 2048 characters is None (the walk records the file ``link_too_long``).

The base URL rule is written here by hand (no ``urllib``): printable ASCII only; scheme ``http``
or ``https`` in lower case; a lower-case host name of letters, digits, ``.`` and ``-`` or a
bracketed IPv6 literal; no credentials; a port only if it is not the scheme's default, without a
leading zero, from 1 to 65535; no query and no fragment; a path that starts and ends with ``/``
without empty, ``.`` or ``..`` segments, whose percent escapes are upper-case.
"""

from __future__ import annotations

from brain.core import connector_api

MAX_LINK_CHARS = 2048
DEFAULT_PORTS = {"http": "80", "https": "443"}
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")
IPV6_CHARS = frozenset("0123456789abcdef:.")
# pchar without "%" (checked separately): unreserved, sub-delims, ":" and "@".
PATH_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~!$&'()*+,;=:@"
)
UPPER_HEX = frozenset("0123456789ABCDEF")


def _host_ok(host: str) -> bool:
    if host.startswith("[") and host.endswith("]"):
        inner = host[1:-1]
        return ":" in inner and set(inner) <= IPV6_CHARS
    return bool(host) and set(host) <= HOST_CHARS and not host.startswith((".", "-"))


def _port_ok(port: str, scheme: str) -> bool:
    return (
        port.isascii()
        and port.isdigit()
        and port[0] != "0"
        and int(port) <= 65535
        and port != DEFAULT_PORTS[scheme]
    )


def _path_ok(path: str) -> bool:
    if not path.startswith("/") or not path.endswith("/"):
        return False
    if path != "/" and any(s in ("", ".", "..") for s in path[1:-1].split("/")):
        return False
    index = 0
    while index < len(path):
        char = path[index]
        if char == "%":
            if not set(path[index + 1 : index + 3]) <= UPPER_HEX or index + 3 > len(path):
                return False
            index += 3
            continue
        if char != "/" and char not in PATH_CHARS:
            return False
        index += 1
    return True


def base_url_ok(value: object) -> bool:
    """True for a base URL in the normal form described above."""
    if not connector_api.text_ok(value, MAX_LINK_CHARS) or type(value) is not str:
        return False
    if not all("\x21" <= char <= "\x7e" for char in value) or "?" in value or "#" in value:
        return False
    scheme, sep, rest = value.partition("://")
    if not sep or scheme not in DEFAULT_PORTS:
        return False
    authority, slash, tail = rest.partition("/")
    if not slash or "@" in authority:
        return False
    host, port = authority, None
    if not authority.endswith("]") and ":" in authority:
        host, _, port = authority.rpartition(":")
    if not _host_ok(host) or (port is not None and not _port_ok(port, scheme)):
        return False
    return _path_ok("/" + tail)


def _percent(segment: str) -> str:
    return "".join(
        chr(byte) if byte in UNRESERVED else f"%{byte:02X}" for byte in segment.encode("utf-8")
    )


def link(base_url: str, segments: tuple[str, ...]) -> str | None:
    """``base_url`` and the percent-encoded escaped segments, or None if it is too long."""
    url = base_url + "/".join(_percent(segment) for segment in segments)
    if len(url) > MAX_LINK_CHARS or not connector_api.text_ok(url, connector_api.MAX_URL_BYTES):
        return None
    return url
