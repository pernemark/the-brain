"""The Confluence Data Center REST client for one contract call (M06-2 decision 6).

Every request goes through ``source.fetcher`` to the configured base URL, context path included,
with ``max_redirects=0``: a 3xx is an unexpected answer, so the credential and every call stay on
one origin. The credential is ``Credential.bearer(<origin>, source.secret("token_ref"))``, built
once per call. API calls leave ``accept`` unset and send their own ``Accept: application/json``,
so a 4xx or 5xx with any body still reaches the client as a status; downloads send neither.
Every path segment and query value is percent-encoded as a whole with nothing safe; an empty,
``.`` or ``..`` value is never requested (:class:`Unrequestable`).

Statuses: 200 is the only success; an API answer must then be ``application/json``, parsed under
:mod:`json_policy`. For the read of the item itself, 404 and 410 are ``ItemGone`` and 401 and 403
``ItemDenied``; any other failure of any read is the method's error: the connector's own
:class:`ConfluenceError` in ``discover``, ``changes`` and ``fetch`` (``ConfluenceTransient`` for
429 and 5xx), and :class:`PermissionUnknown` in ``permissions``. ``ResponseTooLarge`` (tested
before ``FetchFailed``, its base) is ``ItemTooLarge`` in ``fetch`` only. Every error is raised
with fixed text and ``from None``. A request budget, where given, is a guard: past it the call
raises.
"""

from __future__ import annotations

import logging
from typing import Literal

from brain.connectors.confluence.config import ConfluenceConfig
from brain.connectors.confluence.errors import (
    ConfluenceConfigError,
    ConfluenceError,
    ConfluenceTransient,
)
from brain.connectors.confluence.items_policy import encoded, requestable
from brain.connectors.confluence.json_policy import JsonRefused, parse_json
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
    ResponseTooLarge,
    Source,
)

logger = logging.getLogger("brain.connectors.confluence")
Method = Literal["discover", "changes", "fetch", "permissions"]
API = "/rest/api/"
API_MAX_BYTES = 16 * 1024 * 1024
HEADERS = (("Accept", "application/json"),)
Query = tuple[tuple[str, str], ...]


class Unrequestable(ValueError):
    """A value that is never requested (empty, ``.`` or ``..``)."""


class Client:
    """Requests for one contract call of one source; holds nothing beyond the call."""

    __slots__ = ("_budget", "_config", "_credential", "_method", "_source", "requests")

    def __init__(
        self,
        source: Source,
        config: ConfluenceConfig,
        method: Method,
        budget: int | None = None,
    ) -> None:
        self._source = source
        self._config = config
        self._method = method
        self._budget = budget
        self._credential: Credential | None = None
        self.requests = 0

    def __repr__(self) -> str:
        return f"<Client {self._method} {self.requests} requests>"

    def url(self, parts: tuple[str, ...], query: Query = ()) -> str:
        for value in (*parts, *(v for _, v in query)):
            if not requestable(value):
                raise Unrequestable("a value is never requested")
        path = "/".join(encoded(part) for part in parts)
        url = self._config.base_url + API + path
        if query:
            url += "?" + "&".join(f"{encoded(k)}={encoded(v)}" for k, v in query)
        return url

    def fail(self, reason: str, *, item: bool = False, status: int | None = None) -> ConnectorError:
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
            return ConfluenceTransient("server_error" if status != 429 else "rate_limited")
        known = {"gone": "status", "denied": "status", "too_large": "fetch"}
        return ConfluenceError(known.get(reason, reason))

    def _credential_for_call(self) -> Credential:
        if self._credential is None:
            self._credential = Credential.bearer(
                self._config.origin, self._source.secret("token_ref")
            )
        return self._credential

    def _count(self) -> None:
        self.requests += 1
        if self._budget is not None and self.requests > self._budget:
            raise self.fail("budget") from None

    async def _send(self, url: str, max_bytes: int, api: bool) -> HttpResponse:
        error: str | None = None
        try:
            return await self._source.fetcher.get(
                url,
                headers=HEADERS if api else (),
                credential=self._credential_for_call(),
                max_bytes=max_bytes,
                max_redirects=0,
            )
        except ResponseTooLarge:
            error = "too_large"
        except (FetchFailed, FetchRefused):
            error = "fetch"
        raise self.fail(error) from None

    def _checked(self, response: HttpResponse, item: bool, space: bool) -> None:
        status = response.status
        if status == 200:
            return
        logger.info("confluence answered", extra={"fields": {"status": status}})
        if space and status in (404, 410) and self._method != "permissions":
            raise ConfluenceConfigError("space") from None
        raise self._status_error(status, item) from None

    async def get(
        self,
        parts: tuple[str, ...],
        query: Query = (),
        *,
        item: bool = False,
        space: bool = False,
    ) -> object:
        """The decoded body of a 200 to ``GET`` the API path ``parts`` with ``query``.

        ``item``: this is the read of the item itself (404, 410, 401 and 403 map to ``ItemGone``
        and ``ItemDenied``). ``space``: the read of a configured space outside ``permissions``,
        whose 404 or 410 is a config error.
        """
        url = self.url(parts, query)
        self._count()
        response = await self._send(url, API_MAX_BYTES, True)
        self._checked(response, item, space)
        if response.media_type != "application/json":
            raise self.fail("malformed") from None
        refused = False
        try:
            return parse_json(response.content)
        except JsonRefused:
            refused = True
        assert refused
        raise self.fail("malformed") from None

    async def download(self, reference: str, max_bytes: int) -> bytes:
        """The bytes of an accepted download ``reference`` (a path on the base origin)."""
        self._count()
        response = await self._send(self._config.origin + reference, max_bytes, False)
        self._checked(response, True, False)
        return response.content

    def _status_error(self, status: int, item: bool) -> ConnectorError:
        if status in (404, 410):
            return self.fail("gone", item=item)
        if status in (401, 403):
            return self.fail("denied", item=item)
        if status == 429 or 500 <= status <= 599:
            return self.fail("transient", status=status)
        return self.fail("status")
