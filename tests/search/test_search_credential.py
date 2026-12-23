"""The Authorization header of the OpenSearch client, without a node (M08-11 criteria 2 to 5)."""

from __future__ import annotations

import base64
import ssl
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from brain.config import MissingSecret, Settings
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_credential import BasicCredential
from brain.search.search_errors import IndexRejected

URL = "https://search.example.test:9200"
PASSWORD = "synthetic:Pw é"
HEADER = "Basic " + base64.b64encode(f"brain:{PASSWORD}".encode()).decode()


class Node(httpx.AsyncBaseTransport):
    """Answers every request with ``response`` and keeps it."""

    def __init__(self, response: httpx.Response | None = None) -> None:
        self.response = response or httpx.Response(404)
        self.seen: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return self.response


def _settings(directory: Path, **values: Any) -> Settings:
    base = {"search_url": URL, "search_username": "brain", "secrets_dir": directory}
    return Settings(**{**base, **values})


@pytest.mark.anyio
async def test_the_header_is_sent_from_the_password_file(tmp_path: Path) -> None:
    (tmp_path / "search_password").write_text(PASSWORD + "\n", encoding="utf-8")
    node = Node()
    client = OpenSearchClient(_settings(tmp_path), node)
    (tmp_path / "search_password").unlink()  # read once, when the client is built
    assert await client.alias_targets("a") == []
    assert await client.alias_targets("b") == []
    await client.aclose()
    assert [request.headers.get("Authorization") for request in node.seen] == [HEADER, HEADER]


@pytest.mark.anyio
async def test_without_a_username_no_header_and_no_file(tmp_path: Path) -> None:
    node = Node()
    client = OpenSearchClient(_settings(tmp_path, search_username=None), node)
    await client.alias_targets("a")
    await client.aclose()
    assert "Authorization" not in node.seen[0].headers


@pytest.mark.anyio
async def test_a_redirect_is_not_followed_with_the_credential(tmp_path: Path) -> None:
    (tmp_path / "search_password").write_text("synthetic-pw")
    node = Node(httpx.Response(307, headers={"Location": "https://other.example.test/"}))
    client = OpenSearchClient(_settings(tmp_path), node)
    with pytest.raises(IndexRejected):
        await client.alias_targets("a")
    await client.aclose()
    assert [request.url.host for request in node.seen] == ["search.example.test"]


@pytest.mark.parametrize("content", [None, "", "\n"])
def test_no_password_no_client(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / "search_password").write_text(content)
    with pytest.raises(MissingSecret, match="search_password"):
        OpenSearchClient(_settings(tmp_path), Node())


@pytest.mark.parametrize(
    ("content", "error"), [(None, FileNotFoundError), ("not a certificate", ssl.SSLError)]
)
def test_an_unusable_ca_file_no_client(
    tmp_path: Path, content: str | None, error: type[Exception]
) -> None:
    path = tmp_path / "ca.pem"
    if content is not None:
        path.write_text(content)
    with pytest.raises(error):
        OpenSearchClient(_settings(tmp_path, search_username=None, search_ca_file=path))


@pytest.mark.parametrize(
    ("origin", "request_url", "sent"),
    [
        (URL, f"{URL}/_bulk", True),
        ("https://search.example.test", "https://search.example.test:443/x", True),
        (URL, "http://search.example.test:9200/x", False),
        (URL, "https://search.example.test:9201/x", False),
        (URL, "https://other.example.test:9200/x", False),
        ("http://127.0.0.1:9200", "http://127.0.0.1:9200/x", False),
    ],
)
def test_the_header_goes_to_the_https_origin_only(
    origin: str, request_url: str, sent: bool
) -> None:
    auth = BasicCredential(origin, "brain", SecretStr(PASSWORD))
    request = httpx.Request("GET", request_url)
    assert next(auth.auth_flow(request)) is request
    assert request.headers.get("Authorization") == (HEADER if sent else None)


@pytest.mark.anyio
async def test_the_client_verifies_certificates_and_names(tmp_path: Path) -> None:
    client = OpenSearchClient(_settings(tmp_path, search_username=None))
    transport = client._client._transport
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    context = transport._pool._ssl_context
    assert context is not None
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname is True
    await client.aclose()
