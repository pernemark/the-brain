"""The credential the Git mirror store sends (``docs/work/M05-4.md`` decision 7).

:func:`git_credentials_for` chooses by the source's mode (``app_config_policy.auth_mode``), as
``rest_auth.credentials_for`` does, and no mode falls back to the other:

- token mode: :class:`TokenGitCredentials` reads ``source.secret(TOKEN_REF)`` on first use (never
  in a constructor), once per contract call, and returns ``Credential.basic(<web origin>,
  "x-access-token", <the token>)``;
- App mode: :class:`AppGitCredentials` returns the installation token of the connector
  instance's one ``InstallationTokens`` cache (``AppCredentials.git_credential``), already bound
  to the web origin of the API base. ``token_ref`` is never read.

Building a provider reads no secret and does no I/O; a credential is obtained only when a sync
runs. Every Git credential is bound to the web origin, and the store refuses any other. Nothing
here reveals a secret, and no ``repr`` shows one.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Protocol

from brain.connectors.github.app_config_policy import auth_mode
from brain.connectors.github.app_credentials import AppCredentials, InstallationTokens
from brain.connectors.github.app_tokens import Clock, Sleep
from brain.connectors.github.rest_auth import TOKEN_REF
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.token_policy import GIT_USERNAME
from brain.core.connector_api import Credential, InvalidValue, Source


class GitCredentials(Protocol):
    async def credential(self) -> Credential:
        """The credential for the next sync, bound to the web origin."""
        ...


class TokenGitCredentials:
    """The configured token as Git's basic credential for ``web_origin``, read on first use."""

    __slots__ = ("_credential", "_origin", "_source")

    def __init__(self, source: Source, web_origin: str) -> None:
        self._source = source
        self._origin = web_origin
        self._credential: Credential | None = None

    async def credential(self) -> Credential:
        if self._credential is None:
            secret = self._source.secret(TOKEN_REF)
            self._credential = Credential.basic(self._origin, GIT_USERNAME, secret)
        return self._credential

    def __repr__(self) -> str:
        return "<TokenGitCredentials>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("TokenGitCredentials cannot be pickled")


class AppGitCredentials:
    """The GitHub App installation token of the instance's cache, as Git's credential."""

    __slots__ = ("_app",)

    def __init__(self, app: AppCredentials) -> None:
        if type(app) is not AppCredentials:
            raise InvalidValue("AppGitCredentials takes AppCredentials")
        self._app = app

    async def credential(self) -> Credential:
        return await self._app.git_credential()

    def __repr__(self) -> str:
        return "<AppGitCredentials>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("AppGitCredentials cannot be pickled")


def git_credentials_for(
    source: Source,
    settings: SyncSettings,
    *,
    tokens: InstallationTokens,
    clock: Clock,
    sleep: Sleep,
) -> GitCredentials:
    """The Git provider of the mode ``source.config`` configures (module docstring)."""
    app = auth_mode(source.config)
    if app is None:
        return TokenGitCredentials(source, settings.web_origin)
    provider = AppCredentials(source, settings.api, app, tokens=tokens, clock=clock, sleep=sleep)
    return AppGitCredentials(provider)


GitCredentialsFactory = Callable[[Source, SyncSettings], GitCredentials]


def default_git_credentials(
    tokens: InstallationTokens,
    *,
    clock: Clock = time.time,
    sleep: Sleep = asyncio.sleep,
) -> GitCredentialsFactory:
    """A Git provider builder whose App-mode providers share ``tokens`` (the instance's cache)."""
    if type(tokens) is not InstallationTokens:
        raise InvalidValue("default_git_credentials takes InstallationTokens")

    def build(source: Source, settings: SyncSettings) -> GitCredentials:
        return git_credentials_for(source, settings, tokens=tokens, clock=clock, sleep=sleep)

    return build
