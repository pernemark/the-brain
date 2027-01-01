"""The GitHub API base, request URLs and the ``Link`` next check (``docs/work/M05-2.md`` 2, 4).

Pure: no I/O. Nothing here repairs, lower-cases, decodes or re-encodes a value: a value outside
the rules is refused with :class:`ConfigInvalid` (fixed text), or, for a next URL, not followed.

- ``api_url`` is exactly a ``str``: ``https://`` and a host, an optional port, and an empty path
  (github.com: ``https://api.github.com``) or exactly ``/api/v3`` (GitHub Enterprise Server). The
  host is a canonical name (lower-case ASCII labels, at least two, the last starting with a
  letter, no trailing dot) or a canonical dotted IPv4 literal. The port has no leading zero and is
  never ``443``. No user information, query, fragment or trailing slash.
- A request path is a tuple of segments, each exactly a positive ``int`` (never a ``bool``) or
  exactly a ``str`` matching ``[A-Za-z0-9][A-Za-z0-9._-]{0,99}``: never ``.``, ``..``, ``/``,
  ``%`` or whitespace, and never a name starting with ``.``.
- A query is a tuple of ``(name, value)`` pairs: names ``[a-z_]{1,40}``, each at most once;
  values exactly ``str`` or ``int`` (never a ``bool``) matching ``[A-Za-z0-9._,:-]{1,200}``.
- A ``Link`` next URL is used only when it starts with exactly the API base plus ``/``, is at
  most 2048 characters of visible ASCII and holds no ``#``, ``\\``, ``@``, ``.`` or ``..``
  segment, or ``%2f``, ``%2F``, ``%2e`` or ``%2E``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from brain.connectors.github.principal_ids_policy import valid_host
from brain.connectors.github.rest_errors import CallInvalid, ConfigInvalid

MAX_API_URL_LENGTH = 300
MAX_NEXT_URL_LENGTH = 2048
MAX_SEGMENT_INT = 2**63 - 1
GHES_PATH = "/api/v3"
GITHUB_API = "https://api.github.com"
GITHUB_HOST = "github.com"
GITHUB_WEB = "https://github.com"

_API_URL = re.compile(r"https://([a-z0-9.-]+)(?::([1-9][0-9]{0,4}))?(/api/v3)?")
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9][0-9]|[0-9])"
_IPV4 = re.compile(rf"{_OCTET}(?:\.{_OCTET}){{3}}")
_LAST_LABEL = re.compile(r"[a-z][a-z0-9-]*")
_LAST_LABEL_START = re.compile(r"[a-z]")
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_QUERY_NAME = re.compile(r"[a-z_]{1,40}")
_QUERY_VALUE = re.compile(r"[A-Za-z0-9._,:-]{1,200}")
_VISIBLE = re.compile(r"[!-~]+")
_REFUSED_IN_NEXT = ("#", "\\", "@", "%2f", "%2F", "%2e", "%2E")

Segment = str | int
Query = tuple[tuple[str, str | int], ...]


@dataclass(frozen=True)
class ApiBase:
    """``origin`` (``https://host[:port]``) and ``base`` (the origin plus the API path)."""

    origin: str
    base: str


def _host_ok(host: str) -> bool:
    if _IPV4.fullmatch(host) is not None:
        return True
    if not valid_host(host):
        return False
    return _LAST_LABEL.fullmatch(host.rsplit(".", 1)[1]) is not None


def api_base(value: object) -> ApiBase:
    """The checked API base of ``value``; :class:`ConfigInvalid` (``api_url``) otherwise."""
    if type(value) is not str or not value.isascii() or len(value) > MAX_API_URL_LENGTH:
        raise ConfigInvalid("api_url")
    found = _API_URL.fullmatch(value)
    if found is None:
        raise ConfigInvalid("api_url")
    host, port, path = found.group(1), found.group(2), found.group(3)
    if not _host_ok(host):
        raise ConfigInvalid("api_url")
    if (port is not None and not 1 <= int(port) <= 65535) or port == "443":
        raise ConfigInvalid("api_url")
    origin = f"https://{host}" if port is None else f"https://{host}:{port}"
    return ApiBase(origin=origin, base=origin + (path or ""))


def segment_ok(segment: object) -> bool:
    if type(segment) is int:
        return 1 <= segment <= MAX_SEGMENT_INT
    return type(segment) is str and _SEGMENT.fullmatch(segment) is not None


def query_ok(query: object) -> bool:
    if type(query) is not tuple:
        return False
    names: set[str] = set()
    for pair in query:
        if type(pair) is not tuple or len(pair) != 2:
            return False
        name, value = pair
        if type(name) is not str or _QUERY_NAME.fullmatch(name) is None or name in names:
            return False
        names.add(name)
        if type(value) is int:
            if value < 0:
                return False
        elif type(value) is not str or _QUERY_VALUE.fullmatch(value) is None:
            return False
    return True


def url(base: ApiBase, segments: object, query: object = ()) -> str:
    """``base.base + "/" + "/".join(segments)``, then the query in the given order."""
    if type(base) is not ApiBase:
        raise ConfigInvalid("api_url")
    if type(segments) is not tuple or not segments:
        raise CallInvalid("path")
    if not all(segment_ok(segment) for segment in segments):
        raise CallInvalid("path")
    if not query_ok(query):
        raise CallInvalid("query")
    assert isinstance(query, tuple)  # for the type checker: query_ok checked the exact type
    text = base.base + "/" + "/".join(str(segment) for segment in segments)
    if query:
        text += "?" + "&".join(f"{name}={value}" for name, value in query)
    return text


def next_url_ok(base: ApiBase, candidate: str) -> bool:
    """A ``Link`` next target that may be requested (module docstring)."""
    if type(candidate) is not str or not 1 <= len(candidate) <= MAX_NEXT_URL_LENGTH:
        return False
    if _VISIBLE.fullmatch(candidate) is None or not candidate.startswith(base.base + "/"):
        return False
    if any(part in candidate for part in _REFUSED_IN_NEXT):
        return False
    path = candidate[len(base.origin) :].split("?", 1)[0]
    return not any(segment in (".", "..") for segment in path.split("/"))


def under_base(base: ApiBase, final_url: object) -> bool:
    """The response's final URL is on the API origin and under the API base path."""
    return type(final_url) is str and final_url.startswith(base.base + "/")


def web(api: ApiBase) -> tuple[str, str]:
    """The web host and web origin of ``api``: ``github.com`` and ``https://github.com`` for
    exactly ``https://api.github.com``, otherwise the API host and the API origin (its port kept).
    The host must be a canonical host name whose last label starts with a letter (an IPv4 literal
    is refused): :class:`ConfigInvalid` (``host``) otherwise. Used by the source settings and by
    the GitHub App token's Git credential (``docs/work/M05-4.md`` decision 7)."""
    if api.base == GITHUB_API:
        return GITHUB_HOST, GITHUB_WEB
    host = api.origin.removeprefix("https://").split(":", 1)[0]
    if not valid_host(host) or _LAST_LABEL_START.match(host.rsplit(".", 1)[-1]) is None:
        raise ConfigInvalid("host")
    return host, api.origin
