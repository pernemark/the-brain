"""The Confluence Data Center REST client for one contract call (M06-2 decision 6).

Every request goes through ``source.fetcher`` to the configured base URL, context path included,
with ``max_redirects=0``: a 3xx is an unexpected answer, so the credential and every call stay on
one origin. The credential is ``Credential.bearer(<origin>, source.secret("token_ref"))``, built
once per call. API calls leave ``accept`` unset and send their own ``Accept: application/json``,
so a 4xx or 5xx with any body still reaches the client as a status; downloads send neither.
Every path segment and query value is percent-encoded as a whole with nothing safe; an empty,
``.`` or ``..`` value is never requested (:class:`Unrequestable`).

A source that signs in with a password sends ``Credential.basic(<origin>, username,
source.secret("password_ref"))`` instead, and asks for a download with ``os_authType=basic``,
without which Confluence does not read a Basic credential outside its REST API. A refusal of the
password (:mod:`sign_in_policy`) ends the call at once with the method's own error, never
``ItemDenied``, and is kept in a :class:`SignIn` that the connector shares between its calls:
nothing sends that password again (``docs/work/M06-18.md``). A redirect, an answer that cannot be
decoded or whose headers are too large, and a 200 of another media type to an API read are
refusals too (``docs/work/M06-23.md``).

A 429 is a limit of the source as a whole (M06-9), decided before any other reading of the status
for every read of every method. With a valid ``Retry-After`` of at most 60 seconds
(:mod:`retry_after_policy`) the client sleeps that long and sends the request again, at most 3
times in one contract call; each sending counts towards the budget. Otherwise the call raises the
contract's ``RateLimited`` with the wait, or None when the source gives no valid time.

Any other status: 200 is the only success; an API answer must then be ``application/json``,
parsed under :mod:`json_policy`. For the read of the item itself, 404 and 410 are ``ItemGone`` and
401 and 403 ``ItemDenied``; any other failure of any read is the method's error: the connector's own
:class:`ConfluenceError` in ``discover``, ``changes`` and ``fetch`` (``ConfluenceTransient`` for
5xx), and :class:`PermissionUnknown` in ``permissions``. ``ResponseTooLarge`` (tested
before ``FetchFailed``, its base) is ``ItemTooLarge`` in ``fetch`` only. Every error is raised
with fixed text and ``from None``. A request budget, where given, is a guard: past it the call
raises.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal, NoReturn

from brain.connectors.confluence.config import ConfluenceConfig
from brain.connectors.confluence.errors import (
    ConfluenceConfigError,
    ConfluenceError,
    ConfluenceTransient,
)
from brain.connectors.confluence.items_policy import encoded, requestable
from brain.connectors.confluence.json_policy import JsonRefused, parse_json
from brain.connectors.confluence.retry_after_policy import retry_after, sleep_seconds
from brain.connectors.confluence.sign_in_policy import (
    failed_sign_in,
    other_than_api,
    refusal,
)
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

logger = logging.getLogger("brain.connectors.confluence")
Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
Method = Literal["discover", "changes", "fetch", "permissions"]
API = "/rest/api/"
API_MAX_BYTES = 16 * 1024 * 1024
HEADERS = (("Accept", "application/json"),)
BASIC_DOWNLOAD = "os_authType=basic"
ABSENT = object()  # what ``get(..., absent=True)`` gives for a 404
Query = tuple[tuple[str, str], ...]


class Unrequestable(ValueError):
    """A value that is never requested (empty, ``.`` or ``..``)."""


class SignIn:
    """Why the password of one source was refused, once it was (None: it was not)."""

    __slots__ = ("refused",)

    def __init__(self) -> None:
        self.refused: str | None = None

    def __repr__(self) -> str:
        return f"<SignIn {self.refused}>"


class Client:
    """Requests for one contract call of one source; holds nothing beyond the call."""

    __slots__ = (
        "_budget",
        "_clock",
        "_config",
        "_credential",
        "_method",
        "_sign_in",
        "_sleep",
        "_source",
        "_waits",
        "requests",
    )

    def __init__(
        self,
        source: Source,
        config: ConfluenceConfig,
        method: Method,
        budget: int | None = None,
        *,
        clock: Clock,
        sleep: Sleep,
        sign_in: SignIn | None = None,
    ) -> None:
        self._source = source
        self._config = config
        self._method = method
        self._budget = budget
        self._clock = clock
        self._sleep = sleep
        self._waits = 0
        self._sign_in = SignIn() if sign_in is None else sign_in
        self._credential: Credential | None = None
        self.requests = 0

    def __repr__(self) -> str:
        return f"<Client {self._method} {self.requests} requests>"

    def read_time(self) -> datetime:
        return self._clock()

    def url(self, parts: tuple[str, ...], query: Query = ()) -> str:
        for value in (*parts, *(v for _, v in query)):
            if not requestable(value):
                raise Unrequestable("a value is never requested")
        path = "/".join(encoded(part) for part in parts)
        url = self._config.base_url + API + path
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
            return ConfluenceTransient("server_error")
        known = {"gone": "status", "denied": "status", "too_large": "fetch"}
        return ConfluenceError(known.get(reason, reason))

    def _credential_for_call(self) -> Credential:
        if self._credential is None:
            origin, username = self._config.origin, self._config.username
            if username is None:
                self._credential = Credential.bearer(origin, self._source.secret("token_ref"))
            else:
                password = self._source.secret("password_ref")
                self._credential = Credential.basic(origin, username, password)
        return self._credential

    def _count(self) -> None:
        self.requests += 1
        if self._budget is not None and self.requests > self._budget:
            raise self.fail("budget") from None

    async def _send(self, url: str, max_bytes: int, api: bool) -> HttpResponse:
        error: str | None = None
        refused: str | None = None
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
        except (FetchFailed, FetchRefused) as failure:
            error = "fetch"
            if self._config.username is not None:
                refused = failed_sign_in(failure.reason)
        if refused is not None:
            self._refuse(refused)
        raise self.fail(error) from None

    async def _answer(self, url: str, max_bytes: int, api: bool) -> HttpResponse:
        """The answer to one read: never a 429, which is waited out or ends the call."""
        while True:
            refused = None if self._config.username is None else self._sign_in.refused
            if refused is not None:
                raise self.fail(refused) from None
            self._count()
            response = await self._send(url, max_bytes, api)
            self._check_sign_in(response)
            if response.status != 429:
                return response
            logger.info("confluence answered", extra={"fields": {"status": 429}})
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

    def _check_sign_in(self, response: HttpResponse) -> None:
        refused = None if self._config.username is None else refusal(response)
        if refused is not None:
            self._refuse(refused)

    def _refuse(self, refused: str) -> NoReturn:
        """End the use of the password, and this call with it."""
        self._sign_in.refused = refused
        logger.info("confluence refused the sign-in", extra={"fields": {"reason": refused}})
        raise self.fail(refused) from None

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
        absent: bool = False,
    ) -> object:
        """The decoded body of a 200 to ``GET`` the API path ``parts`` with ``query``.

        ``item``: this is the read of the item itself (404, 410, 401 and 403 map to ``ItemGone``
        and ``ItemDenied``). ``space``: the read of a configured space outside ``permissions``,
        whose 404 or 410 is a config error. ``absent``: a 404, and no other status, gives
        :data:`ABSENT`.
        """
        url = self.url(parts, query)
        response = await self._answer(url, API_MAX_BYTES, True)
        if absent and response.status == 404:
            logger.info("confluence answered", extra={"fields": {"status": 404}})
            return ABSENT
        self._checked(response, item, space)
        if response.media_type != "application/json":
            refused_as = None if self._config.username is None else other_than_api(response)
            if refused_as is not None:
                self._refuse(refused_as)
            raise self.fail("malformed") from None
        refused = False
        try:
            return parse_json(response.content)
        except JsonRefused:
            refused = True
        assert refused
        raise self.fail("malformed") from None

    async def download(self, reference: str, max_bytes: int) -> tuple[bytes, str | None]:
        """The bytes of an accepted download ``reference`` (on the base origin), their type."""
        url = self._config.origin + reference
        if self._config.username is not None:
            url += ("&" if "?" in reference else "?") + BASIC_DOWNLOAD
        response = await self._answer(url, max_bytes, False)
        self._checked(response, True, False)
        return response.content, response.media_type

    def _status_error(self, status: int, item: bool) -> ConnectorError:
        if status in (404, 410):
            return self.fail("gone", item=item)
        if status in (401, 403):
            return self.fail("denied", item=item)
        if 500 <= status <= 599:
            return self.fail("transient")
        return self.fail("status")
