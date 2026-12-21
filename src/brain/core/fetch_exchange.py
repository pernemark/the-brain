"""One hop's response: checked, then followed or read (``docs/work/M04-1.md`` 8, 9, 10).

:func:`receive` reads the status and the header block the transport received and gives either
the ``Location`` to follow (a ``GET`` or ``HEAD`` answered 301, 302, 303, 307 or 308 with one
``Location``) or the :class:`HttpResponse`. The content type is checked before any body byte is
read, a ``Content-Length`` over the limit before reading, and the body is read within the limit
(``fetch_body``). :func:`next_url` checks a redirect target.
"""

from __future__ import annotations

from contextlib import aclosing
from dataclasses import replace

from brain.core import fetch_header_policy as headers_policy
from brain.core.connector_errors import FetchFailed, FetchRefused, ResponseTooLarge
from brain.core.fetch_adapters import HopResponse
from brain.core.fetch_body import read_body
from brain.core.fetch_call import Call
from brain.core.fetch_policy import Url, redirect_target
from brain.core.fetch_values import HttpResponse

REDIRECT_STATUSES = (301, 302, 303, 307, 308)
FOLLOWED_METHODS = ("GET", "HEAD")
NO_BODY_STATUSES = (204, 304)


async def receive(response: HopResponse, call: Call, url: Url) -> HttpResponse | str:
    """The response, or the ``Location`` value to follow."""
    status = response.status
    raw = response.headers
    if type(status) is not int or not 200 <= status <= 599:
        raise FetchFailed("protocol")
    if not is_header_block(raw):
        raise FetchFailed("protocol")
    if headers_policy.too_large(raw):
        raise FetchFailed("headers_too_large")
    if call.method in FOLLOWED_METHODS and status in REDIRECT_STATUSES:
        locations = headers_policy.values(raw, "location")
        if len(locations) > 1:
            raise FetchRefused("redirect_url")
        if locations:
            return locations[0]
    media = headers_policy.media_type(raw)
    redirect_class = 300 <= status <= 399  # redirects and 304 carry no content to check
    if (
        call.accept is not None
        and not redirect_class
        and not headers_policy.accepted(media, call.accept)
    ):
        raise FetchFailed("content_type")
    content = b""
    if call.method != "HEAD" and status not in NO_BODY_STATUSES:
        length = headers_policy.content_length(raw)
        if length is not None and length > call.max_bytes:
            raise ResponseTooLarge()
        coding = headers_policy.coding(raw)
        async with aclosing(response.chunks()) as chunks:
            content = await read_body(chunks, coding=coding, limit=call.max_bytes, length=length)
    kept, dropped = headers_policy.returned_headers(raw)
    return HttpResponse(
        status=status,
        url=url.text,
        redirects=(),
        headers=kept,
        dropped_headers=dropped,
        media_type=media,
        charset=headers_policy.charset(raw),
        content=content,
    )


def is_header_block(raw: object) -> bool:
    """Exactly a tuple of pairs of exactly ``str`` (a transport's contract)."""
    if type(raw) is not tuple or not isinstance(raw, tuple):
        return False
    return all(
        type(pair) is tuple
        and isinstance(pair, tuple)
        and len(pair) == 2
        and type(pair[0]) is str
        and type(pair[1]) is str
        for pair in raw
    )


def next_url(current: Url, location: str) -> Url:
    """The redirect target: a URL of criterion 3 form (else ``redirect_url``), never from
    ``https`` to ``http`` (``redirect_downgrade``)."""
    target = redirect_target(current, location)
    if current.scheme == "https" and target.scheme == "http":
        raise FetchRefused("redirect_downgrade")
    return target


def with_history(response: HttpResponse, followed: tuple[str, ...]) -> HttpResponse:
    return replace(response, redirects=followed)
