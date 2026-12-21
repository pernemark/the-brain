"""``GitHubClient``: every GitHub REST request of the connector (``docs/work/M05-2.md``).

The only module of this package that calls ``source.fetcher`` (the M04-1 fetch layer, which
checks every hop). For one source:

- requests go only to URLs built from the checked ``api_url`` and checked path segments and query
  values, or to a checked ``Link`` next target; never to a URL found in a payload;
- the credential comes from the provider, bound to the API origin (decisions 1 and 3); a 401 asks
  the provider once more and repeats the request once, then :class:`AuthFailed`;
- every request sends ``Accept: application/vnd.github+json`` and ``X-GitHub-Api-Version`` as its
  own headers and never passes ``accept``, so the status is read before the content (decision 5);
- a response whose final URL is not under the API base is ``ApiError("redirect")``;
- statuses map by ``status_policy``; rate limits wait by ``rate_policy`` (injected clock and
  sleep); 500, 502, 503, 504 and ``FetchFailed`` ``timeout`` or ``connect`` are retried at most
  twice per request, after 1 and then 4 seconds;
- a 200 must be ``application/json`` (charset absent or ``utf-8``), decoded by ``json_policy``
  within ``max_bytes``; no other body is decoded, logged or kept;
- ``If-None-Match`` goes only with a valid ETag to :meth:`get_object`; :meth:`get_listing` never
  sends one (decision 9) and reads every page or returns ``complete=False``.

Every error has fixed text and is raised outside any ``except`` block (or is the layer's own,
unchanged). One log record per failed call: a fixed message and ``source_id``, ``reason`` and
``status`` only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from brain.connectors.github import api_config_policy, json_policy, paging_policy, rate_policy
from brain.connectors.github.api_config_policy import ApiBase, api_base, next_url_ok, under_base
from brain.connectors.github.records_policy import MAX_ENTRIES, Listing
from brain.connectors.github.rest_auth import CredentialProvider, TokenCredentials
from brain.connectors.github.rest_errors import (
    ApiError,
    ConfigInvalid,
    RateLimited,
    failure,
    log_reason,
)
from brain.connectors.github.rest_values import ApiObject, NotModified, etag_ok
from brain.connectors.github.status_policy import outcome
from brain.core.connector_api import (
    ConnectorError,
    Credential,
    FetchFailed,
    HttpResponse,
    InvalidValue,
    Source,
)

logger = logging.getLogger("brain.connectors.github")
MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_PAGES = paging_policy.MAX_PAGES
API_VERSION = "2022-11-28"
HEADERS = (("Accept", "application/vnd.github+json"), ("X-GitHub-Api-Version", API_VERSION))
TRANSIENT_DELAYS = (1, 4)
RETRIES = len(TRANSIENT_DELAYS)
RETRIED_FETCH_REASONS = frozenset({"timeout", "connect"})
FAILED = "github api call failed"
Path = tuple[str | int, ...]


class _Call:
    """The state of one ``get_object`` or ``get_listing`` call."""

    __slots__ = ("status", "waits")

    def __init__(self) -> None:
        self.status: int | None = None
        self.waits = 0


class GitHubClient:
    """REST requests for one source; built without I/O and without reading a secret."""

    __slots__ = ("_api", "_clock", "_max_bytes", "_provider", "_sleep", "_source")

    def __init__(
        self,
        source: Source,
        *,
        provider: CredentialProvider | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if type(source) is not Source:
            raise InvalidValue("a GitHubClient takes a Source")
        self._source = source
        self._api = api_base(source.config.get("api_url"))
        self._provider = (
            TokenCredentials(source, self._api.origin) if provider is None else provider
        )
        self._clock = clock
        self._sleep = sleep
        self._max_bytes = min(MAX_PAGE_BYTES, source.limits.max_item_bytes)

    @property
    def api(self) -> ApiBase:
        return self._api

    def __repr__(self) -> str:
        return "<GitHubClient>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a GitHubClient cannot be pickled")

    async def get_object(
        self, path: Path, query: api_config_policy.Query = (), *, etag: object = None
    ) -> ApiObject | NotModified:
        """``GET`` one object at ``path``: its decoded body and ETag, or :class:`NotModified`
        when ``etag`` is valid and the API answers 304."""
        call = _Call()
        try:
            url = api_config_policy.url(self._api, path, query)
            response = await self._request(url, etag if etag_ok(etag) else None, call)
            if isinstance(response, NotModified):
                return response
            returned = response.header("etag")
            return ApiObject(self._json(response), returned if etag_ok(returned) else None)
        except ConnectorError as error:
            self._log(error, call)
            raise

    async def get_listing(
        self,
        path: Path,
        query: api_config_policy.Query = (),
        *,
        items_key: str | None = None,
    ) -> Listing:
        """Every entry of every page of the listing at ``path`` (``per_page=100`` added), as one
        :class:`Listing`; ``complete`` is True only when every page was read. With ``items_key``,
        each page is an object whose ``items_key`` holds the entries."""
        call = _Call()
        try:
            return await self._listing(path, query, items_key, call)
        except ConnectorError as error:
            self._log(error, call)
            raise

    async def _listing(
        self, path: object, query: object, items_key: str | None, call: _Call
    ) -> Listing:
        if items_key is not None and type(items_key) is not str:
            raise InvalidValue("items_key must be a str")
        if type(query) is not tuple:
            raise ConfigInvalid("query")
        url = api_config_policy.url(self._api, path, (*query, ("per_page", paging_policy.PER_PAGE)))
        entries: list[dict[str, object]] = []
        seen = {url}
        pages = 0
        while True:
            if pages >= MAX_PAGES:
                return Listing(tuple(entries), False)
            pages += 1
            response = await self._request(url, None, call)
            if isinstance(response, NotModified):  # never: no ETag was sent
                raise ApiError("status") from None
            for entry in self._entries(self._json(response), items_key):
                if len(entries) >= MAX_ENTRIES:
                    return Listing(tuple(entries), False)
                entries.append(entry)
            links = paging_policy.next_link(response.header_values("link"))
            end = paging_policy.page_end(links, response.dropped_headers)
            if end == "last":
                return Listing(tuple(entries), True)
            target = links.next
            if end != "next" or target is None or target in seen:
                return Listing(tuple(entries), False)
            if not next_url_ok(self._api, target):
                return Listing(tuple(entries), False)
            seen.add(target)
            url = target

    @staticmethod
    def _entries(data: object, items_key: str | None) -> list[dict[str, object]]:
        items = data
        if items_key is not None:
            if type(data) is not dict or items_key not in data:
                raise ApiError("json") from None
            items = data[items_key]
        if type(items) is not list:
            raise ApiError("json") from None
        checked: list[dict[str, object]] = []
        for entry in items:
            if type(entry) is not dict:
                raise ApiError("json") from None
            checked.append(entry)
        return checked

    @staticmethod
    def _json(response: HttpResponse) -> object:
        if response.media_type != "application/json" or response.charset not in (None, "utf-8"):
            raise ApiError("content_type") from None
        return json_policy.decode(response.content)

    async def _credential(self) -> Credential:
        credential = await self._provider.credential()
        if type(credential) is not Credential or credential.origin != self._api.origin:
            raise ConfigInvalid("credential") from None
        return credential

    async def _request(self, url: str, etag: str | None, call: _Call) -> HttpResponse | NotModified:
        """The 200 answer to ``GET url`` (or :class:`NotModified`), after the bounded retries."""
        headers = HEADERS if etag is None else (*HEADERS, ("If-None-Match", etag))
        refreshed = False
        transient = 0
        while True:
            credential = await self._credential()
            retried_failure = False
            try:
                response = await self._source.fetcher.get(
                    url, headers=headers, credential=credential, max_bytes=self._max_bytes
                )
            except FetchFailed as error:
                if error.reason not in RETRIED_FETCH_REASONS or transient >= RETRIES:
                    raise
                retried_failure = True
            if retried_failure:
                await self._sleep(TRANSIENT_DELAYS[transient])
                transient += 1
                continue
            call.status = response.status
            if not under_base(self._api, response.url):
                raise ApiError("redirect") from None
            # A 403 whose rate-limit header the layer dropped reads as ``denied`` (ItemDenied): that
            # fails closed (no access is granted, and nothing is reported absent), and the next run
            # reads the resource again.
            kind = outcome(
                response.status,
                etag_sent=etag is not None,
                remaining_zero=rate_policy.seconds(response.header("x-ratelimit-remaining")) == 0,
                retry_after_given=response.header("retry-after") is not None,
            )
            if kind == "data":
                return response
            if kind == "not_modified":
                return NotModified()
            if kind == "auth" and not refreshed:
                refreshed = True
                continue
            if kind == "rate_limited":
                wait = rate_policy.wait_seconds(
                    remaining=response.header("x-ratelimit-remaining"),
                    reset=response.header("x-ratelimit-reset"),
                    retry_after=response.header("retry-after"),
                    now=self._clock(),
                )
                if not rate_policy.may_sleep(wait, call.waits):
                    raise RateLimited(rate_policy.retry_after(wait)) from None
                call.waits += 1
                await self._sleep(wait)
                continue
            if kind == "transient" and transient < RETRIES:
                await self._sleep(TRANSIENT_DELAYS[transient])
                transient += 1
                continue
            raise failure(kind) from None

    def _log(self, error: ConnectorError, call: _Call) -> None:
        logger.warning(
            FAILED,
            extra={
                "fields": {
                    "source_id": str(self._source.id),
                    "reason": log_reason(error),
                    "status": call.status,
                }
            },
        )
