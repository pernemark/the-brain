"""Who answers, and as whom (M06-12 decisions 3 and 4).

- :func:`check_site`: with ``api_base_url`` set, each contract call first reads ``/serverInfo``,
  whose ``baseUrl`` must have the origin of the configured ``base_url``; otherwise the groups of
  one site would be recorded as those of another.
- :func:`signed_in`: ``/myself`` answers ``200`` with an ``accountId``. Jira answers some requests
  without a valid sign-in as an anonymous visitor's, so a listing is trusted only when the same
  account answers before its first and after its last request, and an item is called gone only when
  an account answers.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from brain.connectors.jiracloud.client import Client
from brain.connectors.jiracloud.config import JiraCloudConfig


def _origin(value: object) -> str | None:
    """The ``https`` origin of the URL ``value``, else None."""
    if type(value) is not str:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() != "https" or not host or "@" in parts.netloc:
        return None
    return f"https://{host}" if port is None or port == 443 else f"https://{host}:{port}"


async def check_site(client: Client, config: JiraCloudConfig) -> None:
    if not config.gateway:
        return
    body = await client.get(("serverInfo",))
    if type(body) is not dict or _origin(body.get("baseUrl")) != config.site:
        raise client.fail("site") from None


async def signed_in(client: Client) -> str:
    """The account id ``/myself`` gives; anything else is a refused sign-in."""
    body = await client.get(("myself",))
    ident = body.get("accountId") if type(body) is dict else None
    if type(ident) is not str or not ident:
        raise client.refuse_sign_in() from None
    return ident


async def still_signed_in(client: Client, account: str) -> None:
    if await signed_in(client) != account:
        raise client.refuse_sign_in() from None
