"""A download of an attachment with a user name and a password (M06-18). Synthetic.

As Confluence does outside its REST API, the site reads a Basic credential for a download only
when the URL asks for it with ``os_authType=basic``: without the parameter it answers with a
redirect to the sign-in page.
"""

from __future__ import annotations

from dataclasses import replace

from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport

from .model import LiveTransport

PARAMETER = "&os_authType=basic"
_DOWNLOAD = "/download/attachments/"


def needs_parameter(exchange: Exchange) -> Exchange:
    if _DOWNLOAD not in exchange.url or PARAMETER in exchange.url:
        return exchange
    return replace(exchange, url=exchange.url + PARAMETER)


class BasicDownloads(ReplayTransport):
    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        served = [needs_parameter(e) for e in self.exchanges]
        if _DOWNLOAD in url and PARAMETER not in url:
            login = (("Location", "https://wiki.example.test/confluence/login.action"),)
            served = [Exchange("GET", url, 302, login, b"", (), 1), *served]
        self.exchanges = served
        return await super().send(hop)


class PasswordLive(LiveTransport, BasicDownloads):
    """``LiveTransport`` of a site whose downloads need the parameter."""
