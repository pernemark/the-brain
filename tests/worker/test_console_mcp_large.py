"""A client that floods the operator MCP endpoint with large bodies, against the console's process
(``docs/work/M13-34.md``): real sockets, token files and database. How long a person waits is
measured by hand; here the switch goes through at all, and the source is off. Synthetic data
only."""

from __future__ import annotations

import json
import secrets
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from brain.operations.mcp_edge import AT_ONCE, MAX_BODY_BYTES
from tests.mcp.support import MODES, message, protocol_headers
from tests.worker.console_process import API, Site, started, until

CONNECTIONS = AT_ONCE - 4  # some places are left for another client


def nested(size: int) -> list[object]:
    """Lists in lists of about ``size`` bytes: they cost the parser most."""
    each: list[object] = []
    for _ in range(27):
        each = [each]
    return [each] * (size // 57)


@contextmanager
def flood(site: Site, token: str, mode: str) -> Iterator[Counter[int]]:
    """Each connection sends the next request as soon as it has its answer. Gives the statuses."""
    call = {"name": "check_source", "arguments": {"settings": nested(MAX_BODY_BYTES - 4096)}}
    body = json.dumps(message("tools/call", call, mode), separators=(",", ":")).encode()
    assert MAX_BODY_BYTES * 0.9 < len(body) <= MAX_BODY_BYTES
    headers = [*protocol_headers("tools/call", "check_source", mode)]
    headers.append(("Authorization", f"Bearer {token}"))
    seen: Counter[int] = Counter()
    stop = threading.Event()

    def ask() -> None:
        with httpx.Client(timeout=60) as http:
            while not stop.is_set():
                url = f"http://127.0.0.1:{site.port}/mcp"
                seen[http.post(url, content=body, headers=headers).status_code] += 1

    clients = [threading.Thread(target=ask) for _ in range(CONNECTIONS)]
    for client in clients:
        client.start()
    try:
        yield seen
    finally:
        stop.set()
        for client in clients:
            client.join()


@pytest.mark.parametrize("mode", MODES, ids=["modern", "legacy"])
def test_the_stop_goes_through_a_flood_of_large_bodies(
    own_database_url: str, tmp_path: Path, mode: str
) -> None:
    site = Site(own_database_url, tmp_path)
    site.fields["operator_identities"] = '["operator", "operator-mcp"]'
    site.identity()
    site.identity("operator-mcp")
    token = "canary-mcp-token-" + secrets.token_hex(24)
    site.write_token(token, "operator_mcp_token")
    with started(site) as process:
        source = process.add({})

        def enabled() -> bool:
            ((found,),) = site.sql("SELECT enabled FROM sources")
            return bool(found)

        with flood(site, token, mode) as seen:
            until(lambda: seen[200] and seen[503])  # some take turns, and the fifth is refused
            for _ in range(3):
                site.sql("UPDATE sources SET enabled = true")
                assert process.source("POST", f"/{source['id']}/disable", {})["state"] == "draft"
                assert not enabled()
            site.sql("UPDATE sources SET enabled = true")
            call = {"name": "disable_source", "arguments": {"source": source["id"]}}
            headers = dict(protocol_headers("tools/call", "disable_source", mode))
            headers["Authorization"] = f"Bearer {token}"
            answer = process.send(
                "POST", "/mcp", message("tools/call", call, mode), headers=headers
            )
            assert answer.json()["result"]["isError"] is False
            assert not enabled()
            assert process.send("GET", API).status_code == 200
        assert set(seen) == {200, 503}
