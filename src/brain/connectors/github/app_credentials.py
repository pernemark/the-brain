"""GitHub App installation tokens as the client's credential (``docs/work/M05-5.md`` decision 7).

:class:`InstallationTokens` is the token cache of one ``GitHubConnector`` instance (never module
level, never shared between instances). An entry is keyed by ``(source id, API origin, app_id,
installation_id, private_key_ref)`` and holds only one ``token_policy.Minted``: the token's two
``Credential`` values (the API bearer and the Git ``x-access-token`` basic credential for the web
origin, ``docs/work/M05-4.md`` decision 7) and its ``refresh_at``; never the key or a JWT. An
entry at or past its ``refresh_at`` is dropped when seen; beyond :data:`MAX_CACHED_TOKENS` entries
the least recently used one is evicted. The dictionary is touched only under a
``threading.Lock``, and nothing is awaited while it is held.

:class:`AppCredentials` (one per client, so one per contract call) implements M05-2's
``CredentialProvider``. ``credential()`` holds an ``asyncio.Lock`` across the cache check and the
mint, so concurrent requests of one call share one ``POST``. ``git_credential()`` takes the same
lock and follows the same lookup, refresh rule and mint, and returns the entry's Git credential:
a token minted for a REST call serves a sync, and the reverse. Each returns the cached credential
while ``clock() < refresh_at``; from ``refresh_at`` on it mints a new token. A failed mint raises,
removes the entry and caches nothing: the old token is never returned again, and the next call
tries a new mint. The private key is read at most once per provider, on the first mint, never in
the constructor and never for a call served from the cache. One log record per failed mint: a
fixed message and ``source_id``, ``reason`` and ``status`` only.
"""

from __future__ import annotations

import asyncio
import logging
import threading

from brain.connectors.github.api_config_policy import ApiBase
from brain.connectors.github.app_config_policy import AppSettings
from brain.connectors.github.app_jwt import AppKey, load_key
from brain.connectors.github.app_tokens import Clock, MintCall, Sleep, mint
from brain.connectors.github.rest_errors import log_reason
from brain.connectors.github.token_policy import Minted
from brain.core.connector_api import ConnectorError, Credential, Source

logger = logging.getLogger("brain.connectors.github")
MAX_CACHED_TOKENS = 1024
FAILED = "github app installation token mint failed"
CacheKey = tuple[str, str, int, int, str]


class InstallationTokens:
    """The installation token cache of one connector instance. ``repr`` holds no token; it cannot
    be pickled."""

    __slots__ = ("_entries", "_lock")

    def __init__(self) -> None:
        self._entries: dict[CacheKey, Minted] = {}
        self._lock = threading.Lock()

    def entry(self, key: CacheKey, now: float) -> Minted | None:
        """The cached entry of ``key`` while ``now`` is before its ``refresh_at``; an entry at or
        past it is dropped and None returned."""
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is None or not now < entry.refresh_at:
                return None
            self._entries[key] = entry  # the most recently used is last
            return entry

    def get(self, key: CacheKey, now: float) -> Credential | None:
        """The cached API credential of ``key`` (:meth:`entry`'s rule), or None."""
        entry = self.entry(key, now)
        return None if entry is None else entry.credential

    def put(self, key: CacheKey, minted: Minted) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._entries[key] = minted
            while len(self._entries) > MAX_CACHED_TOKENS:
                del self._entries[next(iter(self._entries))]

    def drop(self, key: CacheKey) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def __repr__(self) -> str:
        return "<InstallationTokens>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("InstallationTokens cannot be pickled")


class AppCredentials:
    """The installation token of the source's GitHub App, bound to ``api.origin``."""

    __slots__ = ("_api", "_app", "_clock", "_key", "_lock", "_sleep", "_source", "_tokens")

    def __init__(
        self,
        source: Source,
        api: ApiBase,
        app: AppSettings,
        *,
        tokens: InstallationTokens,
        clock: Clock,
        sleep: Sleep,
    ) -> None:
        self._source = source
        self._api = api
        self._app = app
        self._tokens = tokens
        self._clock = clock
        self._sleep = sleep
        self._key: AppKey | None = None
        self._lock = asyncio.Lock()

    def _cache_key(self) -> CacheKey:
        app = self._app
        return (
            str(self._source.id),
            self._api.origin,
            app.app_id,
            app.installation_id,
            app.private_key_ref,
        )

    async def credential(self) -> Credential:
        """The installation token as a bearer credential for the API origin."""
        return (await self._minted()).credential

    async def git_credential(self) -> Credential:
        """The same installation token as the Git credential (basic ``x-access-token``) for the
        web origin of the API base (``docs/work/M05-4.md`` decision 7)."""
        return (await self._minted()).git_credential

    async def _minted(self) -> Minted:
        async with self._lock:
            key = self._cache_key()
            cached = self._tokens.entry(key, self._clock())
            if cached is not None:
                return cached
            call = MintCall()
            try:
                if self._key is None:
                    self._key = load_key(self._source)
                minted = await mint(
                    self._source,
                    self._api,
                    self._app,
                    self._key,
                    call,
                    clock=self._clock,
                    sleep=self._sleep,
                )
            except ConnectorError as error:
                self._tokens.drop(key)
                self._log(error, call)
                raise
            self._tokens.put(key, minted)
            return minted

    def _log(self, error: ConnectorError, call: MintCall) -> None:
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

    def __repr__(self) -> str:
        return "<AppCredentials>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("AppCredentials cannot be pickled")
