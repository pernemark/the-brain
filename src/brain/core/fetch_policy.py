"""URLs, hosts, ports and redirects of the fetch layer (pure; no I/O; ``docs/work/M04-1.md`` 3).

One parser: :func:`parse_url` splits a URL once into scheme, host, port and request target, checks
each part, and the transport receives the parts (:class:`Url`), never a string to parse again.
:func:`resolve_reference` resolves a ``Location`` against the current URL (RFC 3986 section 5) and
the result goes through :func:`parse_url` again. Failures raise :class:`FetchRefused` with a reason
only; no text here ever carries the URL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address

from brain.core import text_policy
from brain.core.connector_errors import FetchRefused

MAX_URL_LENGTH = 2048  # characters, as ``connector_fields.MAX_URL_LENGTH``
MAX_HOST_LENGTH = 253
DEFAULT_PORTS = {"http": 80, "https": 443}

_URL = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)([^?#]*)(\?[^#]*)?(#.*)?", re.DOTALL)
# RFC 3986 appendix B, for references that may be relative.
_REFERENCE = re.compile(r"(?:([^:/?#]+):)?(?://([^/?#]*))?([^?#]*)(?:\?([^#]*))?(?:#(.*))?")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_DIGITS = re.compile(r"[1-9][0-9]{0,4}")
_VISIBLE = re.compile(r"[!-~]*")


@dataclass(frozen=True)
class Url:
    """A checked URL in normal form: lower-case ``scheme`` and ``host`` (an IPv6 literal in
    brackets, compressed), the ``port`` as a number, and the request ``target`` (path and query,
    never empty, no fragment)."""

    scheme: str
    host: str
    port: int
    target: str

    @property
    def origin(self) -> tuple[str, str, int]:
        return (self.scheme, self.host, self.port)

    @property
    def authority(self) -> str:
        """``host`` with a non-default port: the ``Host`` header and the URL's authority."""
        if self.port == DEFAULT_PORTS[self.scheme]:
            return self.host
        return f"{self.host}:{self.port}"

    @property
    def text(self) -> str:
        return f"{self.scheme}://{self.authority}{self.target}"

    @property
    def origin_text(self) -> str:
        return f"{self.scheme}://{self.authority}"

    @property
    def literal(self) -> IPv4Address | IPv6Address | None:
        """The host as an address when it is an IP literal, else None (a name)."""
        return literal_of(self.host)


def literal_of(host: str) -> IPv4Address | IPv6Address | None:
    """A normal-form host as an address when it is an IP literal, else None (a name)."""
    if host.startswith("["):
        return IPv6Address(host[1:-1])
    if is_name(host):
        return None
    return IPv4Address(host)


def is_name(host: str) -> bool:
    """A DNS name in normal form: lower-case labels of ``a-z``, ``0-9`` and ``-`` (1 to 63
    characters, no ``-`` at either end), at most 253 characters, no trailing dot, and a last label
    that starts with a letter (so no form a C resolver reads as a number is a name)."""
    if not host or len(host) > MAX_HOST_LENGTH:
        return False
    labels = host.split(".")
    if not all(_LABEL.fullmatch(label) for label in labels):
        return False
    return "a" <= labels[-1][0] <= "z"


def normal_host(host: str) -> str:
    """``host`` (any case; an IPv6 literal in brackets) in normal form, or :class:`FetchRefused`
    (``host``): a DNS name, a canonical dotted-decimal IPv4 literal or a bracketed IPv6 literal
    without a zone identifier."""
    lowered = host.lower()
    if lowered.startswith("[") and lowered.endswith("]") and "%" not in lowered:
        try:
            return f"[{IPv6Address(lowered[1:-1]).compressed}]"
        except ValueError:
            raise FetchRefused("host") from None
    if is_name(lowered):
        return lowered
    try:
        literal = IPv4Address(lowered)
    except ValueError:
        raise FetchRefused("host") from None
    if str(literal) != lowered:
        raise FetchRefused("host")
    return lowered


def check_port(value: str) -> int:
    """A port of ASCII digits, no leading zero, from 1 to 65535, else :class:`FetchRefused`."""
    if _DIGITS.fullmatch(value) is None or int(value) > 65535:
        raise FetchRefused("port")
    return int(value)


def parse_url(url: object) -> Url:
    """``url`` checked and split once; :class:`FetchRefused` (``url``, ``scheme``, ``host`` or
    ``port``) otherwise. The fragment is dropped, never sent."""
    if (
        not text_policy.text_ok(url, text_policy.MAX_URL_BYTES)
        or not isinstance(url, str)  # for the type checker: ``text_ok`` checked the exact type
        or len(url) > MAX_URL_LENGTH
        or _VISIBLE.fullmatch(url) is None
        or "\\" in url
    ):
        raise FetchRefused("url")
    match = _URL.fullmatch(url)
    if match is None:
        named = _SCHEME.match(url)
        if named is not None and named.group(1).lower() not in DEFAULT_PORTS:
            raise FetchRefused("scheme")
        raise FetchRefused("url")
    scheme, authority, path, query, _fragment = match.groups()
    scheme = scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise FetchRefused("scheme")
    if "@" in authority or "%" in authority or not authority:
        raise FetchRefused("url")
    host, port = split_authority(authority, scheme)
    return Url(scheme, normal_host(host), port, (path or "/") + (query or ""))


def split_authority(authority: str, scheme: str) -> tuple[str, int]:
    """(host, port) of an authority without user information."""
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise FetchRefused("host")
        host, rest = authority[: end + 1], authority[end + 1 :]
        if rest == "":
            return host, DEFAULT_PORTS[scheme]
        if not rest.startswith(":"):
            raise FetchRefused("url")
        return host, check_port(rest[1:])
    if authority.count(":") > 1:
        raise FetchRefused("host")
    host, colon, port = authority.partition(":")
    if not host:
        raise FetchRefused("url")
    return host, check_port(port) if colon else DEFAULT_PORTS[scheme]


def parse_origin(origin: object) -> Url:
    """An ``http`` or ``https`` origin: scheme, host and optional port, no path, query or
    fragment; :class:`FetchRefused` otherwise."""
    if not isinstance(origin, str) or not text_policy.text_ok(origin, text_policy.MAX_URL_BYTES):
        raise FetchRefused("url")
    if any(mark in origin.split("://", 1)[-1] for mark in "/?#"):
        raise FetchRefused("url")
    return parse_url(origin)


def remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4."""
    output: list[str] = []
    rest = path
    while rest:
        if rest.startswith("../"):
            rest = rest[3:]
        elif rest.startswith("./") or rest.startswith("/./"):
            rest = rest[2:]
        elif rest == "/.":
            rest = "/"
        elif rest.startswith("/../"):
            rest = rest[3:]
            if output:
                output.pop()
        elif rest == "/..":
            rest = "/"
            if output:
                output.pop()
        elif rest in (".", ".."):
            rest = ""
        else:
            start = 1 if rest.startswith("/") else 0
            end = rest.find("/", start)
            end = len(rest) if end < 0 else end
            output.append(rest[:end])
            rest = rest[end:]
    return "".join(output)


def resolve_reference(base: Url, reference: str) -> str:
    """``reference`` resolved against ``base`` (RFC 3986 section 5.2.2, strict)."""
    match = _REFERENCE.fullmatch(reference)
    if match is None:  # the pattern matches every string; kept for the type checker
        raise FetchRefused("redirect_url")
    scheme, authority, path, query, _fragment = match.groups()
    if scheme is not None:
        target_authority, target_path, target_query = authority, remove_dot_segments(path), query
        return _compose(scheme, target_authority, target_path, target_query)
    if authority is not None:
        return _compose(base.scheme, authority, remove_dot_segments(path), query)
    base_path, _, base_query = base.target.partition("?")
    if path == "":
        target_path = base_path
        target_query = query if query is not None else (base_query if "?" in base.target else None)
    else:
        if path.startswith("/"):
            target_path = remove_dot_segments(path)
        else:
            merged = base_path[: base_path.rfind("/") + 1] + path
            target_path = remove_dot_segments(merged)
        target_query = query
    return _compose(base.scheme, base.authority, target_path, target_query)


def _compose(scheme: str, authority: str | None, path: str, query: str | None) -> str:
    text = f"{scheme}:"
    if authority is not None:
        text += f"//{authority}"
    text += path
    if query is not None:
        text += f"?{query}"
    return text


def redirect_target(base: Url, location: str) -> Url:
    """The URL a ``Location`` value names, checked as a request URL; any failure is
    :class:`FetchRefused` (``redirect_url``)."""
    if _VISIBLE.fullmatch(location) is None or "\\" in location or len(location) > MAX_URL_LENGTH:
        raise FetchRefused("redirect_url")
    try:
        return parse_url(resolve_reference(base, location))
    except FetchRefused:
        pass
    raise FetchRefused("redirect_url")
