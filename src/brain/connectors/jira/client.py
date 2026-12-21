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
own :class:`JiraError` in ``discover``, ``changes`` and ``fetch`` (``JiraTransient`` for 429 and
5xx), and :class:`PermissionUnknown` in ``permissions``. ``ResponseTooLarge`` (tested before
``FetchFailed``, its base) is ``ItemTooLarge`` in ``fetch`` only. Every error is raised with fixed
text and ``from None``. A request budget, where given, is a guard: past it the call raises.
"""

from __future__ import annotations

import logging
from typing import Literal

from brain.connectors.jira.config import JiraConfig
from brain.connectors.jira.errors import JiraConfigError, JiraError, JiraTransient
from brain.connectors.jira.items_policy import encoded, requestable
from brain.connectors.jira.json_policy import JsonRefused, parse_json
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

logger = logging.getLogger("brain.connectors.jira")
Method = Literal["discover", "changes", "fetch", "permissions"]
API = "/rest/api/2/"
API_MAX_BYTES = 16 * 1024 * 1024
HEADERS = (("Accept", "application/json"),)
Query = tuple[tuple[str, str], ...]


class Unrequestable(ValueError):
    """A value that is never requested (empty, ``.`` or ``..``)."""


class Client:
    """Requests for one contract call of one source; holds nothing beyond the call."""

    __slots__ = ("_budget", "_config", "_credential", "_method", "_source", "requests")

    def __init__(
        self, source: Source, config: JiraConfig, method: Method, budget: int | None = None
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
            return ItemGone("the Jira item does not exist")
        if item and reason == "denied":
            return ItemDenied("the Jira item may not be read with the configured token")
        if self._method == "fetch" and reason == "too_large":
            return ItemTooLarge("the Jira item is larger than the limit")
        if self._method == "permissions":
            return PermissionUnknown("a Jira permission read failed")
        if reason == "transient":
            return JiraTransient("server_error" if status != 429 else "rate_limited")
        known = {"gone": "status", "denied": "status", "too_large": "fetch"}
        return JiraError(known.get(reason, reason))

    def _credential_for_call(self) -> Credential:
        if self._credential is None:
            self._credential = Credential.bearer(
                self._config.origin, self._source.secret("token_ref")
            )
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
        except (FetchFailed, FetchRefused):
            error = "fetch"
        raise self.fail(error) from None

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
        url = self.url(parts, query)
        self.requests += 1
        if self._budget is not None and self.requests > self._budget:
            raise self.fail("budget") from None
        response = await self._send(url)
        status = response.status
        if status != 200:
            logger.info("jira answered", extra={"fields": {"status": status}})
            if missing and status == 404:
                return None
            if project and status in (404, 410) and self._method != "permissions":
                raise JiraConfigError("project") from None
            raise self._status_error(status, item) from None
        if response.media_type != "application/json":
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
        if status == 429 or 500 <= status <= 599:
            return self.fail("transient", status=status)
        return self.fail("status")
