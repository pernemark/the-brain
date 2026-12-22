"""``normalise``: the one place where text becomes a web URL in normal form (pure; no I/O).

``raw`` is the text of a configured URL, an ``href`` or a fetch's final URL. The result is a
``WebUrl`` or a ``Refused`` with one reason of ``URL_REASONS``; a bad ``raw`` never raises (a
non-``str`` ``raw`` or a wrong ``base`` type is a programming error and raises ``InvalidValue``).

Steps, in order: text check (``connector_api.text_ok``), trim ASCII whitespace, control
characters, backslash, scheme, credentials, host, port, length. The normal form is: lower-case
scheme and host (IDNA A-labels), default port removed, escapes normalised, dot segments removed,
fragment removed, query normalised by ``query_policy``. Two URLs are the same page exactly when
their ``text`` is equal; ``/docs`` and ``/docs/``, ``http`` and ``https``, and ``www.`` are kept
apart on purpose (decision 4 of ``docs/work/M04-2.md``).

The trust boundary for a request is the fetch layer, which re-checks every URL: this module only
decides what the crawler wants and what one URL is.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass

from brain.connectors.web import host_policy, path_policy, query_policy, reference_policy
from brain.connectors.web.query_policy import QueryRule, QueryRules
from brain.core import connector_api

__all__ = [
    "MAX_URL_LENGTH",
    "URL_REASONS",
    "QueryRule",
    "QueryRules",
    "Refused",
    "WebUrl",
    "normalise",
]

MAX_URL_LENGTH = 2048
URL_REASONS = (
    "text",
    "empty",
    "control",
    "backslash",
    "relative",
    "scheme",
    "credentials",
    "host",
    "port",
    "too_long",
)
SCHEMES = ("http", "https")
_TRIM = " \t\n\x0c\r"


@dataclass(frozen=True)
class Refused:
    """A URL the crawler does not take, with one fixed reason code."""

    reason: str

    def __post_init__(self) -> None:
        if type(self.reason) is not str or self.reason not in URL_REASONS:
            raise connector_api.InvalidValue("reason is not a URL refusal reason")


def _compose(scheme: str, host: str, port: int | None, path: str, query: str | None) -> str:
    shown_port = "" if port is None else f":{port}"
    return f"{scheme}://{host}{shown_port}{path}" + ("" if query is None else f"?{query}")


@dataclass(frozen=True)
class WebUrl:
    """A URL in normal form. Built by ``normalise``; the constructor refuses what it would not make.

    ``port`` is ``None`` for the scheme's default; ``query`` is ``None`` or non-empty text.
    """

    scheme: str
    host: str
    port: int | None
    path: str
    query: str | None

    def __post_init__(self) -> None:
        bad = connector_api.InvalidValue("not a web URL in normal form")
        if type(self.scheme) is not str or self.scheme not in SCHEMES:
            raise bad
        if type(self.host) is not str or host_policy.normal_host(self.host) != self.host:
            raise bad
        if self.port is not None and (
            type(self.port) is not int
            or not 1 <= self.port <= host_policy.MAX_PORT
            or self.port == host_policy.DEFAULT_PORTS[self.scheme]
        ):
            raise bad
        if type(self.path) is not str or not self.path.startswith("/"):
            raise bad
        if path_policy.normalise_path(self.path) != self.path:
            raise bad
        if self.query is not None and (
            type(self.query) is not str
            or self.query == ""
            or query_policy.normalise_query(self.query, QueryRules()) != self.query
        ):
            raise bad
        text = self.text
        if len(text) > MAX_URL_LENGTH or not connector_api.text_ok(
            text, connector_api.MAX_URL_BYTES
        ):
            raise bad

    @functools.cached_property
    def text(self) -> str:
        """The whole URL in normal form: visible ASCII, at most ``MAX_URL_LENGTH`` characters.

        Computed once per instance (M04-4 criterion 13), so every holder of the URL shares one
        string; it is not a field, so equality, hash and ``repr`` are unchanged."""
        return _compose(self.scheme, self.host, self.port, self.path, self.query)

    @property
    def effective_port(self) -> int:
        return self.port if self.port is not None else host_policy.DEFAULT_PORTS[self.scheme]


def _authority_of(base: WebUrl) -> str:
    return base.host + ("" if base.port is None else f":{base.port}")


def _has_control(text: str) -> bool:
    return any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in text)


def normalise(
    raw: str,
    *,
    base: WebUrl | None = None,
    query: QueryRules = QueryRules(),  # noqa: B008
) -> WebUrl | Refused:
    """The normal form of ``raw`` (a reference when ``base`` is given), or why it is refused."""
    if type(raw) is not str:
        raise connector_api.InvalidValue("raw must be a string")
    if base is not None and type(base) is not WebUrl:
        raise connector_api.InvalidValue("base must be a WebUrl or None")
    if type(query) is not QueryRules:
        raise connector_api.InvalidValue("query must be QueryRules")
    if not connector_api.text_ok(raw, connector_api.MAX_URL_BYTES):
        return Refused("text")
    trimmed = raw.strip(_TRIM)
    if trimmed == "" and base is None:
        return Refused("empty")
    if _has_control(trimmed):
        return Refused("control")
    if "\\" in trimmed:
        return Refused("backslash")
    reference = reference_policy.split_reference(trimmed)
    if reference is None or (reference.scheme is not None and reference.scheme not in SCHEMES):
        return Refused("scheme")
    if reference.scheme is None:
        if base is None:
            return Refused("relative")
        reference = reference_policy.resolve(
            reference, base.scheme, _authority_of(base), base.path, base.query
        )
    return _from_parts(reference, query)


def _from_parts(reference: reference_policy.Reference, rules: QueryRules) -> WebUrl | Refused:
    scheme = reference.scheme
    authority = reference.authority
    if scheme is None or authority is None:
        return Refused("host")
    if "@" in authority:
        return Refused("credentials")
    split = host_policy.split_authority(authority)
    host = None if split is None else host_policy.normal_host(split[0])
    if split is None or host is None:
        return Refused("host")
    port: int | None = None
    if split[1] is not None:
        port = host_policy.parse_port(split[1])
        if port is None:
            return Refused("port")
        if port == host_policy.DEFAULT_PORTS[scheme]:
            port = None
    path = path_policy.normalise_path(reference.path)
    normal_query = query_policy.normalise_query(reference.query, rules)
    if len(_compose(scheme, host, port, path, normal_query)) > MAX_URL_LENGTH:
        return Refused("too_long")
    return WebUrl(scheme, host, port, path, normal_query)
