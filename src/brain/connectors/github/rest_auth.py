"""The credential the GitHub REST client sends (``docs/work/M05-2.md`` decisions 1 and 3).

The client asks a :class:`CredentialProvider` for a ``Credential`` before each request, and once
more after a 401 (an expired GitHub App installation token, M05-5). The credential must be bound
to the API origin; the client refuses any other.

:class:`TokenCredentials` is the token provider: it reads the source's ``token_ref`` secret once
per client, on first use (never in a constructor: no secret is read where a factory runs), and
wraps it as ``Credential.bearer(api_origin, secret)``. The fetch layer writes ``Authorization``
only on a hop of that origin. The token never enters a header the client builds, a URL, a log
record, an error or a ``repr``; nothing here reveals the secret.

:func:`credentials_for` chooses the provider from the source's settings (``docs/work/M05-5.md``
decision 1): :class:`TokenCredentials` in token mode, ``AppCredentials`` (GitHub App installation
tokens, cached in the connector instance's ``InstallationTokens``) in App mode. It reads no secret
and does no I/O, and there is no fallback from one mode to the other.
"""

from __future__ import annotations

from typing import Protocol

from brain.connectors.github.api_config_policy import ApiBase
from brain.connectors.github.app_config_policy import auth_mode
from brain.connectors.github.app_credentials import AppCredentials, InstallationTokens
from brain.connectors.github.app_tokens import Clock, Sleep
from brain.core.connector_api import Credential, Source

TOKEN_REF = "token_ref"


class CredentialProvider(Protocol):
    async def credential(self) -> Credential:
        """The credential for the next request, bound to the API origin."""
        ...


class TokenCredentials:
    """The configured token as a bearer credential for ``api_origin``, read on first use."""

    __slots__ = ("_credential", "_origin", "_source")

    def __init__(self, source: Source, api_origin: str) -> None:
        self._source = source
        self._origin = api_origin
        self._credential: Credential | None = None

    async def credential(self) -> Credential:
        if self._credential is None:
            self._credential = Credential.bearer(self._origin, self._source.secret(TOKEN_REF))
        return self._credential

    def __repr__(self) -> str:
        return "<TokenCredentials>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("TokenCredentials cannot be pickled")


def credentials_for(
    source: Source, api: ApiBase, *, tokens: InstallationTokens, clock: Clock, sleep: Sleep
) -> CredentialProvider:
    """The provider of the mode ``source.config`` configures; ``ConfigInvalid`` for none."""
    app = auth_mode(source.config)
    if app is None:
        return TokenCredentials(source, api.origin)
    return AppCredentials(source, api, app, tokens=tokens, clock=clock, sleep=sleep)
