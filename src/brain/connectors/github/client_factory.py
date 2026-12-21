"""``GitHubConnector``'s default client factory (``docs/work/M05-5.md`` decision 2).

:func:`default_client_factory` returns a function that builds one ``GitHubClient`` per contract
call, with the credential provider the source's settings choose (``rest_auth.credentials_for``):
the token, or the GitHub App's installation tokens cached in ``tokens``. Building a client reads
no secret and does no I/O. The cache is the one passed in, owned by one connector instance; this
module keeps none.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from brain.connectors.github.api_config_policy import api_base
from brain.connectors.github.app_credentials import InstallationTokens
from brain.connectors.github.rest_auth import credentials_for
from brain.connectors.github.rest_client import GitHubClient
from brain.core.connector_api import InvalidValue, Source


def default_client_factory(
    tokens: InstallationTokens,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Callable[[Source], GitHubClient]:
    """A client builder whose App-mode providers share ``tokens``."""
    if type(tokens) is not InstallationTokens:
        raise InvalidValue("default_client_factory takes InstallationTokens")

    def build(source: Source) -> GitHubClient:
        if type(source) is not Source:
            raise InvalidValue("a GitHubClient takes a Source")
        api = api_base(source.config.get("api_url"))
        provider = credentials_for(source, api, tokens=tokens, clock=clock, sleep=sleep)
        return GitHubClient(source, provider=provider, clock=clock, sleep=sleep)

    return build
