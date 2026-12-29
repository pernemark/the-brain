"""The Confluence Cloud REST client for one contract call (M06-15).

Every request goes through ``source.fetcher`` to ``<api base>/wiki/...``. The credential is
``Credential.basic(<api origin>, account, source.secret("token_ref"))``, built once per call; the
fetch layer sends it to that origin only. No redirect is followed, with one exception: the
download of an attachment may be redirected once, through the same guarded layer, which checks the
new address and sends the other origin no credential. Its address is never stored or logged.
Requests are ``GET``, and ``POST`` to ``users-bulk``, which changes nothing.

A 429 is a limit of the source as a whole (M06-9): with a valid ``Retry-After`` of at most 60
seconds the client sleeps and sends the request again, at most 3 times in one contract call;
otherwise the call raises the contract's ``RateLimited``.

Any other status: 200 is the only success, and an API answer must be ``application/json``. For
the read of the item itself, 404 and 410 are ``ItemGone`` and 401 and 403 ``ItemDenied``; any
other failure of any read is the method's error: the connector's own in ``discover``, ``changes``
and ``fetch``, :class:`PermissionUnknown` in ``permissions``. ``ResponseTooLarge`` is
``ItemTooLarge`` in ``fetch`` only. Every error is raised with fixed text and ``from None``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal

from brain.connectors.confluencecloud.config import CloudConfig
from brain.connectors.confluencecloud.errors import (
    ConfluenceCloudError,
    ConfluenceCloudTransient,
)
from brain.connectors.confluencecloud.items_policy import encoded, requestable
from brain.connectors.confluencecloud.json_policy import JsonRefused, parse_json
from brain.connectors.confluencecloud.retry_after_policy import retry_after, sleep_seconds
from brain.core.connector_api import (
    ConnectorError,
    Credential,
    FetchFailed,
    FetchRefused,
    HttpResponse,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    PermissionUnknown,
    RateLimited,
    ResponseTooLarge,
    Source,
)

logger = logging.getLogger("brain.connectors.confluencecloud")
Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
Method = Literal["discover", "changes", "fetch", "permissions"]
Version = Literal["v1", "v2"]
ROOTS: dict[Version, str] = {"v1": "/wiki/rest/api/", "v2": "/wiki/api/v2/"}
API_MAX_BYTES = 16 * 1024 * 1024
ACCEPT = (("Accept", "application/json"),)
CONTENT_TYPE = (("Content-Type", "application/json"),)
Query = tuple[tuple[str, str], ...]


class Unrequestable(ValueError):
    """A value that is never requested (empty, ``.`` or ``..``)."""


class BadRequest(Exception):
    """A 400 to a read that asked to see it (``changes`` with a cursor)."""


class Client:
    """Requests for one contract call of one source; holds nothing beyond the call."""

    __slots__ = (
        "_budget",
        "_clock",
        "_config",
        "_credential",
        "_method",
        "_sleep",
        "_source",
        "_waits",
        "requests",
    )

    def __init__(
        self,
        source: Source,
        config: CloudConfig,
        method: Method,
        budget: int | None = None,
        *,
        clock: Clock,
        sleep: Sleep,
    ) -> None:
        self._source = source
        self._config = config
        self._method = method
        self._budget = budget
        self._clock = clock
        self._sleep = sleep
        self._waits = 0
        self._credential: Credential | None = None
        self.requests = 0

    def __repr__(self) -> str:
        return f"<Client {self._method} {self.requests} requests>"

    def url(self, version: Version, parts: tuple[str, ...], query: Query = ()) -> str:
        for value in (*parts, *(v for _, v in query)):
            if not requestable(value):
                raise Unrequestable("a value is never requested")
        url = self._config.api_base + ROOTS[version] + "/".join(encoded(p) for p in parts)
        if query:
            url += "?" + "&".join(f"{encoded(k)}={encoded(v)}" for k, v in query)
        return url

    def fail(self, reason: str, *, item: bool = False) -> ConnectorError:
        """The error of this method for ``reason`` (fixed text)."""
        if item and reason == "gone":
            return ItemGone("the Confluence item does not exist")
        if item and reason == "denied":
            return ItemDenied("the Confluence item may not be read with the configured token")
        if self._method == "fetch" and reason == "too_large":
            return ItemTooLarge("the Confluence item is larger than the limit")
        if self._method == "permissions":
            return PermissionUnknown("a Confluence permission read failed")
        if reason == "transient":
            return ConfluenceCloudTransient("server_error")
        known = {"gone": "status", "denied": "status", "too_large": "fetch"}
        return ConfluenceCloudError(known.get(reason, reason))

    def _credential_for_call(self) -> Credential:
        if self._credential is None:
            self._credential = Credential.basic(
                self._config.api_origin, self._config.account, self._source.secret("token_ref")
            )
        return self._credential

    def _count(self) -> None:
        self.requests += 1
        if self._budget is not None and self.requests > self._budget:
            raise self.fail("budget") from None

    async def _send(
        self, url: str, max_bytes: int, body: bytes | None, redirects: int
    ) -> HttpResponse:
        headers = () if redirects else ACCEPT
        error: str | None = None
        try:
            return await self._source.fetcher.request(
                "GET" if body is None else "POST",
                url,
                headers=headers if body is None else headers + CONTENT_TYPE,
                body=body,
                credential=self._credential_for_call(),
                max_bytes=max_bytes,
                max_redirects=redirects,
            )
        except ResponseTooLarge:
            error = "too_large"
        except (FetchFailed, FetchRefused):
            error = "fetch"
        raise self.fail(error) from None

    async def _answer(
        self, url: str, max_bytes: int, body: bytes | None = None, redirects: int = 0
    ) -> HttpResponse:
        """The answer to one request: never a 429, which is waited out or ends the call."""
        while True:
            self._count()
            response = await self._send(url, max_bytes, body, redirects)
            if response.status != 429:
                return response
            logger.info("confluencecloud answered", extra={"fields": {"status": 429}})
            wait = retry_after(
                response.header_values("Retry-After"),
                response.header_values("Date"),
                self._clock(),
            )
            seconds = sleep_seconds(wait, self._waits)
            if seconds is None:
                raise RateLimited(wait) from None
            self._waits += 1
            await self._sleep(seconds)

    def _checked(self, response: HttpResponse, item: bool) -> None:
        status = response.status
        if status == 200:
            return
        logger.info("confluencecloud answered", extra={"fields": {"status": status}})
        raise self._status_error(status, item) from None

    def _json(self, response: HttpResponse, item: bool) -> object:
        self._checked(response, item)
        if response.media_type != "application/json":
            raise self.fail("malformed") from None
        refused = False
        try:
            return parse_json(response.content)
        except JsonRefused:
            refused = True
        assert refused
        raise self.fail("malformed") from None

    async def get(
        self,
        version: Version,
        parts: tuple[str, ...],
        query: Query = (),
        *,
        item: bool = False,
        bad_request: bool = False,
    ) -> object:
        """The decoded body of a 200 to ``GET``. ``item``: the read of the item itself (404,
        410, 401 and 403 map to ``ItemGone`` and ``ItemDenied``). ``bad_request``: a 400 raises
        :class:`BadRequest`."""
        response = await self._answer(self.url(version, parts, query), API_MAX_BYTES)
        if bad_request and response.status == 400:
            raise BadRequest()
        return self._json(response, item)

    async def post(self, parts: tuple[str, ...], payload: object) -> object:
        """The decoded body of a 200 to a read that the API offers as ``POST`` (version 2)."""
        body = json.dumps(payload, separators=(",", ":")).encode()
        response = await self._answer(self.url("v2", parts), API_MAX_BYTES, body)
        return self._json(response, False)

    async def download(self, parts: tuple[str, ...], query: Query, max_bytes: int) -> bytes:
        """The bytes of an attachment, over at most one redirect."""
        response = await self._answer(self.url("v1", parts, query), max_bytes, redirects=1)
        # After the redirect the answer is not the API's: it says nothing about the item.
        self._checked(response, not response.redirects)
        return response.content

    def _status_error(self, status: int, item: bool) -> ConnectorError:
        if status in (404, 410):
            return self.fail("gone", item=item)
        if status in (401, 403):
            return self.fail("denied", item=item)
        if 500 <= status <= 599:
            return self.fail("transient")
        return self.fail("status")
