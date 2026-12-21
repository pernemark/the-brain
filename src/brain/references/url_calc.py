"""URL scanning and the normal form of an absolute URL (pure, linear time, M09-3 criterion 3).

No ``urllib``. The normal form is the one connectors give ``canonical_url``: lower-case scheme and
host, no default port, no credentials, no fragment, path and query as written.
"""

from __future__ import annotations

import re

from brain.core.text_policy import MAX_KEY_BYTES
from brain.references.reference import CONTROL_CHARS

URL_START = re.compile(r"https?://", re.IGNORECASE)
RUN_END = re.compile(r"""[\s<>"`]""")
_CLOSERS = re.compile(r"[)\]]")
_AUTHORITY_END = re.compile(r"[/?#]")
_HOST = re.compile(r"[A-Za-z0-9.-]+")
_IPV6 = re.compile(r"[0-9A-Fa-f:.]{2,45}")
_PORT = re.compile(r"[1-9][0-9]{0,4}")
_TRAILING = ".,;:!?'*"
_DEFAULT_PORTS = {"http": "80", "https": "443"}
MAX_HOST = 253


def run_end(text: str, start: int) -> int:
    """End of the run of characters that can be in a URL, from ``start``."""
    found = RUN_END.search(text, start)
    return len(text) if found is None else found.start()


def cut_run(text: str, start: int, end: int) -> int:
    """End of the URL in ``text[start:end]``: the first ``)`` or ``]`` that closes no ``(`` or
    ``[`` opened inside it, else ``end``. Linear: each bracket is visited once."""
    parens = squares = 0
    seen = start
    for found in _CLOSERS.finditer(text, start, end):
        at = found.start()
        parens += text.count("(", seen, at)
        squares += text.count("[", seen, at)
        seen = at + 1
        if text[at] == ")":
            if parens == 0:
                return at
            parens -= 1
        else:
            if squares == 0:
                return at
            squares -= 1
    return end


def trim_url(raw: str) -> str:
    """Drop trailing sentence punctuation."""
    return raw.rstrip(_TRAILING)


def _host_and_port(authority: str, scheme: str) -> str | None:
    """``host`` or ``host:port`` in normal form, or ``None`` if invalid."""
    if authority.startswith("["):
        close = authority.find("]")
        inner = authority[1:close] if close > 0 else ""
        if not _IPV6.fullmatch(inner) or ":" not in inner:
            return None
        host, rest = "[" + inner.lower() + "]", authority[close + 1 :]
        if rest and not rest.startswith(":"):
            return None
        port = rest[1:] if rest else None
    else:
        host, sep, port_text = authority.partition(":")
        port = port_text if sep else None
        host = host.lower()
        if not _HOST.fullmatch(host) or len(host) > MAX_HOST:
            return None
        if any(label == "" for label in host.split(".")):
            return None
    if port is None:
        return host
    if not _PORT.fullmatch(port) or int(port) > 65535:
        return None
    return host if _DEFAULT_PORTS[scheme] == port else f"{host}:{port}"


def normalize_url(raw: str) -> tuple[str | None, str | None]:
    """``(target, None)`` for an http or https URL, or ``(None, reason)``.

    ``raw`` starts with ``http://`` or ``https://`` in any case. Reasons: ``credentials``,
    ``host``, ``too_long``, ``invalid``. Nothing of ``raw`` is kept in a refusal.
    """
    scheme, _, rest = raw.partition("://")
    scheme = scheme.lower()
    cut = _AUTHORITY_END.search(rest)
    authority, tail = (rest, "") if cut is None else (rest[: cut.start()], rest[cut.start() :])
    tail = tail.partition("#")[0]
    if "@" in authority:
        return None, "credentials"
    hostport = _host_and_port(authority, scheme)
    if hostport is None:
        return None, "host"
    target = f"url:{scheme}://{hostport}{tail}"
    if len(target) > MAX_KEY_BYTES:
        return None, "too_long"
    if CONTROL_CHARS.search(target):
        return None, "invalid"
    try:
        size = len(target.encode("utf-8"))
    except UnicodeEncodeError:
        return None, "invalid"
    return (target, None) if size <= MAX_KEY_BYTES else (None, "too_long")
