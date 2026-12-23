"""How the mirror store reaches a remote: the URL, the credential and the pinned addresses.

``docs/work/M05-7.md`` decisions 4 to 6. :class:`PinnedRemote` is the real transport: the URL goes
through ``git_url_policy`` (plain ``http`` only with an allow-list entry for this source, host and
port), a credential must be exactly a :class:`Credential` for the URL's exact origin (over
``http`` only with ``plain_http_credentials``), and the addresses come from one call of the
source's own ``Fetcher.pin``; its refusals propagate unchanged. Nothing reaches ``git`` before all
of that passed, and the ``Authorization`` value is revealed (``fetch_values.authorization``) only
into the :class:`~brain.core.git_calls.RemoteSpec` environment.

The D7 fake's transport (``brain.testing.fake_git``) implements the same :class:`Remote`
protocol with ``git_process.local_remote``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from brain.core import git_process
from brain.core.connector_errors import FetchRefused
from brain.core.fetch_client import Fetcher
from brain.core.fetch_policy import Url
from brain.core.fetch_values import Credential, authorization
from brain.core.git_calls import RemoteSpec
from brain.core.git_url_policy import remote_url


class Remote(Protocol):
    """Turns a remote URL and an optional credential into what ``git`` is given."""

    @property
    def fetcher(self) -> Fetcher | None: ...

    async def prepare(self, url: object, credential: object) -> RemoteSpec: ...


def check_credential(credential: object, url: Url, *, plain_http: bool) -> Credential | None:
    """``credential`` if it may go to ``url``'s origin, else ``FetchRefused("credential")``."""
    if credential is None:
        return None
    if type(credential) is not Credential:
        raise FetchRefused("credential")
    if credential.origin_url.origin != url.origin:
        raise FetchRefused("credential")
    if url.scheme == "http" and not plain_http:
        raise FetchRefused("credential")
    return credential


class PinnedRemote:
    """The real transport: pins through the source's fetcher, verifies TLS against the bundle."""

    __slots__ = ("_bundle", "_fetcher")

    def __init__(self, fetcher: Fetcher, bundle: Callable[[], Path]) -> None:
        if type(fetcher) is not Fetcher:
            raise TypeError("a PinnedRemote takes the core's Fetcher")
        self._fetcher = fetcher
        self._bundle = bundle

    def __repr__(self) -> str:
        return "<PinnedRemote>"

    @property
    def fetcher(self) -> Fetcher | None:
        return self._fetcher

    async def prepare(self, url: object, credential: object) -> RemoteSpec:
        parsed = remote_url(url)
        if parsed.scheme == "http" and not self._fetcher.http_allowed(parsed.host, parsed.port):
            raise FetchRefused("scheme")
        plain = self._fetcher.plain_http_credentials(parsed.host, parsed.port)
        checked = check_credential(credential, parsed, plain_http=plain)
        pinned = await self._fetcher.pin(parsed.host, parsed.port)
        value = None if checked is None else authorization(checked)
        return git_process.https_remote(parsed, pinned, self._bundle(), value)
