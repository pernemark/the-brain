"""The Jira Cloud REST client for one contract call (M06-12 decisions 2 and 9).

Every request is a ``GET`` of version 2 of the API through ``source.fetcher`` to the configured API
address, with ``max_redirects=0``: a 3xx is an error, so the credential and every call stay on one
origin. The credential is ``Credential.basic(<that origin>, account,
source.secret("token_ref"))``. Every path segment and query value is percent-encoded as a whole; an
empty, ``.`` or ``..`` value is never requested (:class:`Unrequestable`).

Statuses: 200 is the only success, with media type ``application/json``, parsed under
:mod:`json_policy`. A ``401`` is the sign-in refused, never a denial of an item: it ends the call,
and a redirect ends it too; either is kept in a :class:`SignIn` that the connector shares between
the calls of one job, so a refused token is not sent again (as ``docs/work/M06-17.md`` 4). For the
read of the item itself 404 and 410 are ``ItemGone`` and 403 ``ItemDenied``. Every other failure is
the method's error: :class:`JiraCloudError` (:class:`JiraCloudTransient` for a 5xx) in
``discover``, ``changes`` and ``fetch``, :class:`PermissionUnknown` in ``permissions``.
``ResponseTooLarge`` is ``ItemTooLarge`` in ``fetch`` only. Errors have fixed text and no cause.

A 429 is a limit of the source as a whole, decided before any other reading of the status
(``docs/work/M06-10.md``): :class:`Waits` sleeps a short wait and the request is sent again, each
sending counted towards the budget; otherwise the call raises the contract's ``RateLimited``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal

from brain.connectors.jiracloud.config import JiraCloudConfig
from brain.connectors.jiracloud.errors import (
    JiraCloudConfigError,
    JiraCloudError,
    JiraCloudTransient,
)
from brain.connectors.jiracloud.items_policy import encoded, requestable
from brain.connectors.jiracloud.json_policy import JsonRefused, parse_json
from brain.connectors.jiracloud.retry_after_policy import retry_after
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

logger = logging.getLogger("brain.connectors.jiracloud")
Method = Literal["discover", "changes", "fetch", "permissions"]
API = "/rest/api/2/"
API_MAX_BYTES = 16 * 1024 * 1024
HEADERS = (("Accept", "application/json"),)
Query = tuple[tuple[str, str], ...]
Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
MAX_WAIT_SECONDS = 60
MAX_WAITS = 3


class Unrequestable(ValueError):
    """A value that is never requested (empty, ``.`` or ``..``)."""


class Waits:
    """The waits at a rate limit in one contract call, shared by every client of the call: at most
    :data:`MAX_WAITS`, each of 1 to :data:`MAX_WAIT_SECONDS` seconds."""

    __slots__ = ("_clock", "_left", "_sleep")

    def __init__(self, clock: Clock, sleep: Sleep) -> None:
        self._clock = clock
        self._sleep = sleep
        self._left = MAX_WAITS

    def __repr__(self) -> str:
        return f"<Waits {self._left} left>"

    async def wait(self, response: HttpResponse) -> None:
        """Sleep as long as the 429 ``response`` asks; raise ``RateLimited`` with its wait when
        that is too long or not given, or when no wait is left."""
        asked = retry_after(
            response.header_values("retry-after"), response.header_values("date"), self._clock()
        )
        if asked is None or asked > MAX_WAIT_SECONDS or self._left == 0:
            raise RateLimited(asked)
        self._left -= 1
        await self._sleep(max(asked, 1))


class SignIn:
    """Whether the token of one source was refused in this job."""

    __slots__ = ("refused",)

    def __init__(self) -> None:
        self.refused = False

    def __repr__(self) -> str:
        return f"<SignIn refused={self.refused}>"


class Client:
    """Requests for one contract call of one source; holds nothing beyond the call."""

    __slots__ = (
        "_budget",
        "_config",
        "_credential",
        "_method",
        "_sign_in",
        "_source",
        "_waits",
        "requests",
    )

    def __init__(
        self,
        source: Source,
        config: JiraCloudConfig,
        method: Method,
        waits: Waits,
        sign_in: SignIn,
        budget: int | None = None,
    ) -> None:
        self._source = source
        self._config = config
        self._method = method
        self._waits = waits
        self._sign_in = sign_in
        self._budget = budget
        self._credential: Credential | None = None
        self.requests = 0

    def __repr__(self) -> str:
        return f"<Client {self._method} {self.requests} requests>"

    def url(self, parts: tuple[str, ...], query: Query = ()) -> str:
        for value in (*parts, *(v for _, v in query)):
            if not requestable(value):
                raise Unrequestable("a value is never requested")
        url = self._config.api + API + "/".join(encoded(part) for part in parts)
        if query:
            url += "?" + "&".join(f"{encoded(k)}={encoded(v)}" for k, v in query)
        return url

    def fail(self, reason: str, *, item: bool = False) -> ConnectorError:
        """The error of this method for ``reason`` (fixed text)."""
        if item and reason == "gone":
            return ItemGone("the Jira item does not exist")
        if item and reason == "denied":
            return ItemDenied("the Jira item may not be read with the configured account")
        if self._method == "fetch" and reason == "too_large":
            return ItemTooLarge("the Jira item is larger than the limit")
        if self._method == "permissions":
            return PermissionUnknown("a Jira permission read failed")
        if reason == "transient":
            return JiraCloudTransient("server_error")
        if reason == "site":
            return JiraCloudConfigError("site")
        known = {"gone": "status", "denied": "status", "too_large": "fetch"}
        return JiraCloudError(known.get(reason, reason))

    def refuse_sign_in(self) -> ConnectorError:
        """The sign-in did not hold: remember it and give the method's error."""
        self._sign_in.refused = True
        logger.info("jiracloud sign-in not accepted", extra={"fields": {}})
        return self.fail("sign_in")

    def _credential_for_call(self) -> Credential:
        if self._credential is None:
            token = self._source.secret("token_ref")
            self._credential = Credential.basic(self._config.origin, self._config.account, token)
        return self._credential

    async def _send(self, url: str) -> HttpResponse:
        error: str | None = None
        try:
            return await self._source.fetcher.get(
                url,
                headers=HEADERS,
                credential=self._credential_for_call(),
                max_bytes=API_MAX_BYTES,
                max_redirects=0,
            )
        except ResponseTooLarge:
            error = "too_large"
        except FetchRefused as refusal:
            if refusal.reason == "redirect_limit":  # a login page, say: not sent there again
                self._sign_in.refused = True
            error = "fetch"
        except FetchFailed:
            error = "fetch"
        raise self.fail(error) from None

    async def _answer(self, url: str) -> HttpResponse:
        """The response to ``url`` that is no 429, after the waits the source asked for."""
        while True:
            if self._sign_in.refused:
                raise self.fail("sign_in") from None
            self.requests += 1
            if self._budget is not None and self.requests > self._budget:
                raise self.fail("budget") from None
            response = await self._send(url)
            if response.status != 200:
                logger.info("jiracloud answered", extra={"fields": {"status": response.status}})
            if response.status == 401:
                raise self.refuse_sign_in() from None
            if response.status != 429:
                return response
            await self._waits.wait(response)

    async def get(
        self,
        parts: tuple[str, ...],
        query: Query = (),
        *,
        item: bool = False,
        project: bool = False,
        gone: bool = False,
        restartable: bool = False,
    ) -> object | None:
        """The decoded body of a 200 to ``GET`` the API path ``parts`` with ``query``.

        ``item``: this is the read of the item itself (404 and 410 are ``ItemGone``, 403
        ``ItemDenied``). ``project``: the read of a configured project outside ``permissions``,
        whose 404 or 410 is a config error. ``gone``: a 404 gives None. ``restartable``: a 400
        gives None.
        """
        response = await self._answer(self.url(parts, query))
        status = response.status
        if status != 200:
            if (restartable and status == 400) or (gone and status == 404):
                return None
            if project and status in (404, 410) and self._method != "permissions":
                raise JiraCloudConfigError("project") from None
            raise self._status_error(status, item) from None
        if response.media_type != "application/json":
            raise self.fail("malformed") from None
        refused = False
        try:
            body = parse_json(response.content)
        except JsonRefused:
            refused = True
        if refused or body is None:
            raise self.fail("malformed") from None
        return body

    def _status_error(self, status: int, item: bool) -> ConnectorError:
        if status in (404, 410):
            return self.fail("gone", item=item)
        if status == 403:
            return self.fail("denied", item=item)
        if 500 <= status <= 599:
            return self.fail("transient")
        return self.fail("status")
