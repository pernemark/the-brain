"""Remote URLs of the Git mirror store (pure; ``docs/work/M05-7.md`` decision 4).

One parser: the URL goes through the fetch layer's :func:`~brain.core.fetch_policy.parse_url`
(criterion 3 of M04-1: scheme, host and port forms, no user information, visible ASCII, at most
2048 characters), then the stricter Git rules here: no query and no fragment, and a path of
``[A-Za-z0-9._~/-]`` that starts with ``/`` with no empty, ``.`` or ``..`` segment and no segment
starting with ``-``. Everything else, ``file:``, ``ext::``, ``ssh://``, ``git://``, scp-like
``host:path``, a local path and ``fd::`` included, is :class:`FetchRefused` (``url`` or
``scheme``). Whether plain ``http`` is allowed is the caller's (an allow-list entry for the source,
host and port). No error carries the URL.
"""

from __future__ import annotations

import re

from brain.core.connector_errors import FetchRefused
from brain.core.fetch_policy import Url, parse_url

_PATH = re.compile(r"(/[A-Za-z0-9._~-]+)+")


def remote_url(url: object) -> Url:
    """``url`` checked as a Git remote; ``http`` is returned as such for the caller to check."""
    if type(url) is not str or url.startswith("-") or "#" in url or "?" in url:
        raise FetchRefused("url")
    parsed = parse_url(url)
    path = parsed.target
    if _PATH.fullmatch(path) is None:
        raise FetchRefused("url")
    for segment in path.split("/")[1:]:
        if segment in (".", "..") or segment.startswith("-"):
            raise FetchRefused("url")
    return parsed
