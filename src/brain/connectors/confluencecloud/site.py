"""Whose answers these are: the site of the API and the account of the token (M06-15).

**The API must belong to the site** (decision 2): with ``api_base_url`` set, ``_links.base`` of
the answer must have the origin of ``base_url``; a missing one is a mismatch. Otherwise the groups
of one site would be recorded as those of another. **An expired token must not look like an empty
site** (decision 3): ``/user/current`` says who is signed in, ``known`` with an ``accountId``.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from brain.connectors.confluencecloud.client import Client
from brain.connectors.confluencecloud.config import CloudConfig
from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError
from brain.core.connector_api import PermissionUnknown


def _origin(url: object) -> str | None:
    if type(url) is not str:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or "@" in parts.netloc or not parts.hostname:
        return None
    host = parts.hostname.lower()
    return f"https://{host}" if port is None or port == 443 else f"https://{host}:{port}"


def _matches(config: CloudConfig, body: object) -> bool:
    if not config.separate:
        return True
    links = body.get("_links") if type(body) is dict else None
    base = links.get("base") if type(links) is dict else None
    return _origin(base) == config.base_url


def check_listing_site(config: CloudConfig, body: object) -> None:
    """For ``discover``, ``changes`` and ``fetch``."""
    if not _matches(config, body):
        raise ConfluenceCloudConfigError("site")


def check_evidence_site(config: CloudConfig, body: object) -> None:
    """For ``permissions``."""
    if not _matches(config, body):
        raise PermissionUnknown("the Confluence API does not answer for the configured site")


async def signed_in(client: Client) -> str:
    """The ``accountId`` of the account the token is signed in as."""
    body = await client.get("v1", ("user", "current"))
    account = body.get("accountId") if type(body) is dict else None
    if type(body) is not dict or body.get("type") != "known":
        raise client.fail("account")
    if type(account) is not str or not account:
        raise client.fail("account")
    return account
