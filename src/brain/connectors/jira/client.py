"""The Jira Data Center REST client for one contract call (M06-6 decision 6).

Every request goes through ``source.fetcher`` to the configured base URL, context path included,
with ``max_redirects=0``: a 3xx is an unexpected answer, so the credential and every call stay on
one origin. The credential is ``Credential.bearer(<origin>, source.secret("token_ref"))``, built
once per call. ``accept`` is left unset and the connector sends its own
``Accept: application/json``, so a 4xx or 5xx with any body still reaches the client as a status.
Every path segment and query value is percent-encoded as a whole with nothing safe; an empty,
``.`` or ``..`` value is never requested (:class:`Unrequestable`).

Statuses: 200 is the only success, and its media type must be ``application/json``; the body is
parsed under :mod:`json_policy`. For the read of the item itself, 404 and 410 are ``ItemGone`` and
401 and 403 ``ItemDenied``; any other failure of any read is the method's error: the connector's
own :class:`JiraError` in ``discover``, ``changes`` and ``fetch`` (``JiraTransient`` for a 5xx),
and :class:`PermissionUnknown` in ``permissions``. ``ResponseTooLarge`` (tested before
``FetchFailed``, its base) is ``ItemTooLarge`` in ``fetch`` only. Every error is raised with fixed
text and ``from None``. A request budget, where given, is a guard: past it the call raises.

A source that signs in with a password sends ``Credential.basic(<origin>, username,
source.secret("password_ref"))`` instead. A refusal of it (:mod:`sign_in_policy`) ends the call at
once with the method's own error, never ``ItemDenied``, and is kept in a :class:`SignIn` that the
connector shares between its calls: nothing sends that password again (``docs/work/M06-17.md`` 4).
A redirect, an answer that cannot be decoded or whose headers are too large, and a 200 of another
media type are refusals too (``docs/work/M06-23.md``).

A 429 is a limit of the source as a whole and is decided before any other reading of the status,
for every read of every method (``docs/work/M06-10.md``). :class:`Waits` sleeps a short wait and
the request is sent again, each sending counted towards the budget; otherwise the call raises the
contract's ``RateLimited``, never an error of its own.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal, NoReturn

from brain.connectors.jira.config import JiraConfig
from brain.connectors.jira.errors import JiraConfigError, JiraError, JiraTransient
from brain.connectors.jira.items_policy import encoded, requestable
from brain.connectors.jira.json_policy import JsonRefused, parse_json
from brain.connectors.jira.retry_after_policy import retry_after
from brain.connectors.jira.sign_in_policy import (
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

logger = logging.getLogger("brain.connectors.jira")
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
        config: JiraConfig,
        method: Method,
        waits: Waits,
        budget: int | None = None,
        sign_in: SignIn | None = None,
    ) -> None:
        self._source = source
        self._config = config
        self._method = method
        self._waits = waits
        self._budget = budget
        self._sign_in = SignIn() if sign_in is None else sign_in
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

    def fail(self, reason: str, *, item: bool = False) -> ConnectorError:
        """The error of this method for ``reason`` (fixed text)."""
        if item and reason == "gone":
            return ItemGone("the Jira item does not exist")
        if item and reason == "denied":
            return ItemDenied("the Jira item may not be read with the configured token")
        if self._method == "fetch" and reason == "too_large":
            return ItemTooLarge("the Jira item is larger than the limit")
        if self._method == "permissions":
            return PermissionUnknown("a Jira permission read failed")
        if reason == "transient":
            return JiraTransient("server_error")
        known = {"gone": "status", "denied": "status", "too_large": "fetch"}
        return JiraError(known.get(reason, reason))

    def _credential_for_call(self) -> Credential:
        if self._credential is None:
            origin, username = self._config.origin, self._config.username
            if username is None:
                self._credential = Credential.bearer(origin, self._source.secret("token_ref"))
            else:
                password = self._source.secret("password_ref")
                self._credential = Credential.basic(origin, username, password)
        return self._credential

    async def _send(self, url: str) -> HttpResponse:
        error: str | None = None
        refused: str | None = None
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
        except (FetchFailed, FetchRefused) as failure:
            error = "fetch"
            if self._config.username is not None:
                refused = failed_sign_in(failure.reason)
        if refused is not None:
            self._refuse(refused)
        raise self.fail(error) from None

    async def _answer(self, url: str) -> HttpResponse:
        """The response to ``url`` that is no 429, after the waits the source asked for."""
        while True:
            refused = None if self._config.username is None else self._sign_in.refused
            if refused is not None:
                raise self.fail(refused) from None
            self.requests += 1
            if self._budget is not None and self.requests > self._budget:
                raise self.fail("budget") from None
            response = await self._send(url)
            if response.status != 200:
                logger.info("jira answered", extra={"fields": {"status": response.status}})
            self._check_sign_in(response)
            if response.status != 429:
                return response
            await self._waits.wait(response)

    def _check_sign_in(self, response: HttpResponse) -> None:
        refused = None if self._config.username is None else refusal(response)
        if refused is not None:
            self._refuse(refused)

    def _refuse(self, refused: str) -> NoReturn:
        """End the use of the password, and this call with it."""
        self._sign_in.refused = refused
        logger.info("jira refused the sign-in", extra={"fields": {"reason": refused}})
        raise self.fail(refused) from None

    async def get(
        self,
        parts: tuple[str, ...],
        query: Query = (),
        *,
        item: bool = False,
        missing: bool = False,
        project: bool = False,
    ) -> object | None:
        """The decoded body of a 200 to ``GET`` the API path ``parts`` with ``query``.

        ``item``: this is the read of the item itself (404, 410, 401 and 403 map to ``ItemGone``
        and ``ItemDenied``). ``missing``: a 404 gives None (a user read, decision 3).
        ``project``: the read of a configured project outside ``permissions``, whose 404 or 410 is
        a config error.
        """
        response = await self._answer(self.url(parts, query))
        status = response.status
        if status != 200:
            if missing and status == 404:
                return None
            if project and status in (404, 410) and self._method != "permissions":
                raise JiraConfigError("project") from None
            raise self._status_error(status, item) from None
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

    def _status_error(self, status: int, item: bool) -> ConnectorError:
        if status in (404, 410):
            return self.fail("gone", item=item)
        if status in (401, 403):
            return self.fail("denied", item=item)
        if 500 <= status <= 599:
            return self.fail("transient")
        return self.fail("status")
