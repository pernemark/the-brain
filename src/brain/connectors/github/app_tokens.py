"""The installation token mint (``docs/work/M05-5.md`` decisions 4, 5, 6 and 8).

The second module of the package that calls ``source.fetcher``, for exactly one request kind:
``POST <api base>/app/installations/<installation_id>/access_tokens`` with an empty body, the
headers ``Accept: application/vnd.github+json`` and ``X-GitHub-Api-Version`` (``accept`` unset),
``max_redirects=0`` (a redirected mint is refused and the JWT never reaches a second hop) and
``max_bytes=MAX_TOKEN_RESPONSE_BYTES``.

Each ``POST`` attempt signs a new JWT from the clock at that attempt and sends it only as
``Credential.bearer(api_origin, ...)``: never in ``headers``, never on another request, never
twice. ``minted_at`` is the clock taken before the attempt that returned the 201.

The answer maps by ``token_policy``: a rate limit waits by ``rate_policy`` (at most
``MAX_WAITS`` waits of at most ``MAX_WAIT_SECONDS``, then ``RateLimited``); 500, 502, 503, 504
and ``FetchFailed`` ``timeout`` or ``connect`` are retried twice after 1 and 4 seconds. A non-201
body is never decoded or kept. Every error has fixed text and is raised ``from None`` outside any
``except`` block (or is the layer's own, unchanged). This module logs nothing; the provider logs
one record per failed mint with the status recorded in :class:`MintCall`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from brain.connectors.github import api_config_policy, rate_policy, token_policy
from brain.connectors.github.api_config_policy import ApiBase, under_base
from brain.connectors.github.app_config_policy import AppSettings
from brain.connectors.github.app_jwt import AppKey, sign_jwt
from brain.connectors.github.rest_errors import (
    ApiError,
    ApiUnavailable,
    AppAuthFailed,
)
from brain.connectors.github.token_policy import Minted
from brain.core.connector_api import (
    ConnectorError,
    Credential,
    FetchFailed,
    HttpResponse,
    RateLimited,
    Source,
)

MAX_TOKEN_RESPONSE_BYTES = 64 * 1024
API_VERSION = "2022-11-28"
HEADERS = (("Accept", "application/vnd.github+json"), ("X-GitHub-Api-Version", API_VERSION))
TRANSIENT_DELAYS = (1, 4)
RETRIES = len(TRANSIENT_DELAYS)
RETRIED_FETCH_REASONS = frozenset({"timeout", "connect"})
Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class MintCall:
    """The state of one mint: the last status received and the rate-limit waits so far."""

    __slots__ = ("status", "waits")

    def __init__(self) -> None:
        self.status: int | None = None
        self.waits = 0


def mint_url(api: ApiBase, app: AppSettings) -> str:
    return api_config_policy.url(
        api, ("app", "installations", app.installation_id, "access_tokens")
    )


def _failure(kind: str) -> ConnectorError:
    if kind == "jwt":
        return AppAuthFailed("jwt")
    if kind == "installation":
        return AppAuthFailed("installation")
    if kind == "transient":
        return ApiUnavailable()
    return ApiError("status")


async def _post(source: Source, url: str, credential: Credential) -> HttpResponse:
    return await source.fetcher.request(
        "POST",
        url,
        headers=HEADERS,
        body=None,
        credential=credential,
        max_bytes=MAX_TOKEN_RESPONSE_BYTES,
        max_redirects=0,
    )


async def mint(
    source: Source,
    api: ApiBase,
    app: AppSettings,
    key: AppKey,
    call: MintCall,
    *,
    clock: Clock,
    sleep: Sleep,
) -> Minted:
    """A new installation token for ``app``, after the bounded retries and waits."""
    url = mint_url(api, app)
    _host, web_origin = api_config_policy.web(api)  # before the POST: a refused host mints nothing
    transient = 0
    while True:
        minted_at = clock()
        credential = Credential.bearer(api.origin, sign_jwt(key, minted_at, app.app_id))
        retried_failure = False
        try:
            response = await _post(source, url, credential)
        except FetchFailed as error:
            if error.reason not in RETRIED_FETCH_REASONS or transient >= RETRIES:
                raise
            retried_failure = True
        if retried_failure:
            await sleep(TRANSIENT_DELAYS[transient])
            transient += 1
            continue
        call.status = response.status
        if not under_base(api, response.url):
            raise ApiError("redirect") from None
        kind = token_policy.outcome(
            response.status,
            remaining_zero=rate_policy.seconds(response.header("x-ratelimit-remaining")) == 0,
            retry_after_given=response.header("retry-after") is not None,
        )
        if kind == "data":
            return token_policy.minted(
                media_type=response.media_type,
                charset=response.charset,
                content=response.content,
                origin=api.origin,
                web_origin=web_origin,
                minted_at=minted_at,
            )
        if kind == "rate_limited":
            wait = rate_policy.wait_seconds(
                remaining=response.header("x-ratelimit-remaining"),
                reset=response.header("x-ratelimit-reset"),
                retry_after=response.header("retry-after"),
                now=clock(),
            )
            if not rate_policy.may_sleep(wait, call.waits):
                raise RateLimited(rate_policy.retry_after(wait)) from None
            call.waits += 1
            await sleep(wait)
            continue
        if kind == "transient" and transient < RETRIES:
            await sleep(TRANSIENT_DELAYS[transient])
            transient += 1
            continue
        raise _failure(kind) from None
