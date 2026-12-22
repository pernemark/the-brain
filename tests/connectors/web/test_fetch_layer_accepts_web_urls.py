"""Criterion 12 of M04-4 (M04-2 hand-off): the fetch layer accepts every URL the crawler makes.

The seeded generator of M04-2 criterion 7 (the ``generated_urls`` fixture of ``conftest.py``) is
normalised under every query rule set and relative to a base. Each resulting ``WebUrl`` is sent
through the real ``Fetcher`` (M04-1's request checks, policy and address checks) over a replay
transport that answers 200 to anything. The fake resolver answers every name with a documentation
address (RFC 5737), and the allow-list this test sets opens the documentation networks for each
host and port. Every URL must reach the transport unchanged, and none may be refused. No socket
is opened.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from uuid import uuid4

import pytest

from brain.connectors.web.url_policy import QueryRule, QueryRules, WebUrl, normalise
from brain.core.fetch_adapters import Hop, check_hop
from brain.testing.fake_fetch import Replayed, ReplayTransport, replay_fetcher

pytestmark = pytest.mark.anyio

RULESETS = [
    QueryRules(),
    QueryRules(sort=True),
    QueryRules((QueryRule("prefix", "utm_"), QueryRule("name", "sessionid")), sort=True),
    QueryRules((QueryRule("name", "a"), QueryRule("prefix", "p"))),
]
DOC_V4 = "192.0.2.1"
DOC_NETWORKS = ["192.0.2.0/24", "2001:db8::/32"]
DEFAULT_PORT = {"http": 80, "https": 443}


@dataclass
class Anything(ReplayTransport):
    """Answers 200 with an empty body to every request and records the URL it was given."""

    seen: list[str] = field(default_factory=list)

    async def send(self, hop: Hop) -> Replayed:
        check_hop(hop)
        self.seen.append(hop.url.text)
        return Replayed(200, (("Content-Type", "text/plain"),), b"")


def crawler_urls(generated: list[str]) -> list[WebUrl]:
    base = normalise("https://site.test/a/b/c.html?x=1")
    assert isinstance(base, WebUrl)
    found: dict[str, WebUrl] = {}
    for rules in RULESETS:
        for raw in generated:
            for result in (normalise(raw, query=rules), normalise(raw, base=base, query=rules)):
                if isinstance(result, WebUrl):
                    found.setdefault(result.text, result)
    return list(found.values())


def allow_list(urls: list[WebUrl], source: str) -> list[dict[str, object]]:
    ports: dict[str, set[int]] = defaultdict(set)
    for url in urls:
        ports[url.host].add(url.effective_port)
    return [
        {"sources": [source], "host": host, "ports": sorted(found), "networks": DOC_NETWORKS}
        for host, found in sorted(ports.items())
    ]


def is_literal(host: str) -> bool:
    return host.startswith("[") or host.replace(".", "").isdigit()


async def test_every_crawler_url_reaches_the_transport_unchanged(
    generated_urls: list[str],
) -> None:
    urls = crawler_urls(generated_urls)
    assert len(urls) > 1000
    assert {url.scheme for url in urls} == {"http", "https"}
    assert any(url.port is not None for url in urls)
    assert any(url.host.startswith("[") for url in urls)
    assert any(url.host.startswith("xn--") for url in urls)
    source_id = uuid4()
    transport = Anything([])
    answers = {url.host: (DOC_V4,) for url in urls if not is_literal(url.host)}
    fetcher = replay_fetcher(
        transport,
        source_id=source_id,
        allow=allow_list(urls, str(source_id)),
        answers=answers,
    )
    refused: list[str] = []
    for url in urls:
        try:
            response = await fetcher.get(url.text)
        except Exception as error:  # every refusal is collected and shown
            refused.append(f"{type(error).__name__}: {url.text}")
            continue
        assert response.status == 200
    assert refused == []
    assert transport.seen == [url.text for url in urls]
