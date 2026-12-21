"""The per-source fetch policy, built from the operator's settings (``docs/work/M04-1.md`` 2, 11).

:func:`for_source` gives the only :class:`FetchPolicy` a :class:`~brain.core.fetch_client.Fetcher`
accepts: the allow-list entries that list this source, the default ports, the limits and the
User-Agent. Connectors cannot import this module (ADR 0003 rule 1); nothing in a source's config,
a connector or a response can add to the allow-list.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_network
from pathlib import Path
from uuid import UUID

from brain.config import DEFAULT_MAX_ITEM_BYTES, Settings
from brain.core.address_policy import AllowEntry


@dataclass(frozen=True)
class FetchPolicy:
    """What one source's fetcher may do. ``network`` False refuses every request (no network)."""

    source_id: UUID | None
    network: bool
    entries: tuple[AllowEntry, ...]
    ports: frozenset[int]
    connect_timeout: float
    read_timeout: float
    total_timeout: float
    dns_timeout: float
    max_redirects: int
    max_bytes: int
    user_agent: str
    ca_file: Path | None

    def plain_http_credentials(self, host: str, port: int) -> bool:
        """An entry for this source, ``host`` and ``port`` lets a credential go over ``http``."""
        return any(
            entry.plain_http_credentials and entry.matches(self._source(), host, port)
            for entry in self.entries
        )

    def _source(self) -> UUID:
        assert self.source_id is not None  # only a networked policy is asked
        return self.source_id


def for_source(settings: Settings, source_id: UUID) -> FetchPolicy:
    """The policy of source ``source_id`` under ``settings``."""
    if type(source_id) is not UUID:
        raise TypeError("a fetch policy is built for a source UUID")
    entries = tuple(
        AllowEntry(
            sources=frozenset(item.sources),
            host=item.host,
            ports=frozenset(item.ports),
            networks=tuple(ip_network(network, strict=True) for network in item.networks),
            plain_http_credentials=item.plain_http_credentials,
        )
        for item in settings.fetch_allow
        if source_id in item.sources
    )
    return FetchPolicy(
        source_id=source_id,
        network=True,
        entries=entries,
        ports=frozenset(settings.fetch_ports),
        connect_timeout=settings.fetch_connect_timeout_seconds,
        read_timeout=settings.fetch_read_timeout_seconds,
        total_timeout=settings.fetch_total_timeout_seconds,
        dns_timeout=settings.fetch_dns_timeout_seconds,
        max_redirects=settings.fetch_max_redirects,
        max_bytes=settings.max_item_bytes,
        user_agent=settings.fetch_user_agent,
        ca_file=settings.fetch_ca_file,
    )


def no_network_policy() -> FetchPolicy:
    """The policy of a fetcher that reaches nothing."""
    return FetchPolicy(
        source_id=None,
        network=False,
        entries=(),
        ports=frozenset(),
        connect_timeout=1.0,
        read_timeout=1.0,
        total_timeout=1.0,
        dns_timeout=1.0,
        max_redirects=0,
        max_bytes=DEFAULT_MAX_ITEM_BYTES,
        user_agent="brain",
        ca_file=None,
    )
