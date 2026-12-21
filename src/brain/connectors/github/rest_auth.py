"""The credential the GitHub REST client sends (``docs/work/M05-2.md`` decisions 1 and 3).

The client asks a :class:`CredentialProvider` for a ``Credential`` before each request, and once
more after a 401 (an expired GitHub App installation token, M05-5). The credential must be bound
to the API origin; the client refuses any other.

:class:`TokenCredentials` is the token provider: it reads the source's ``token_ref`` secret once
per client, on first use (never in a constructor: no secret is read where a factory runs), and
wraps it as ``Credential.bearer(api_origin, secret)``. The fetch layer writes ``Authorization``
only on a hop of that origin. The token never enters a header the client builds, a URL, a log
record, an error or a ``repr``; nothing here reveals the secret.
"""

from __future__ import annotations

from typing import Protocol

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
