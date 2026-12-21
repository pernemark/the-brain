"""M08-1 criterion 5: the HTTP adapter's request. Against the local stand-in; synthetic texts."""

import json
from pathlib import Path

import pytest

from brain.core.embeddings import EmbeddingInputError, EmbeddingsConfigError, EmbeddingsFailed
from brain.core.http_embedder import HttpEmbedder
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.core.embeddings_support import (
    embed_texts,
    http_embedder,
    settings_for,
)

pytestmark = pytest.mark.anyio


def expected_body(prefix: str, texts: list[str]) -> bytes:
    payload = {
        "model": "test-model",
        "input": [prefix + t for t in texts],
        "encoding_format": "float",
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


async def test_the_request_is_exactly_the_documented_one() -> None:
    texts = ["Kvartalsrapport f\u00f6r 2025", "lønn \u4e2d"]
    with EmbeddingsStandIn(8) as stand_in:
        embedder = HttpEmbedder(
            settings_for(
                stand_in.url, embeddings_query_prefix="query: ", embeddings_document_prefix="doc> "
            )
        )
        await embed_texts(embedder, tuple(texts), "query")
        await embed_texts(embedder, tuple(texts), "document")
        await embedder.aclose()
        query, document = stand_in.requests
    assert query.body == expected_body("query: ", texts)
    assert document.body == expected_body("doc> ", texts)
    assert query.body != document.body
    for request in (query, document):
        assert (request.method, request.path) == ("POST", "/v1/embeddings")
        assert request.headers["content-type"] == "application/json"
        assert request.headers["accept"] == "application/json"
        assert request.headers["user-agent"].startswith("brain-embeddings/")
        assert "authorization" not in request.headers


async def test_a_path_prefix_is_kept() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        embedder = http_embedder(stand_in.url + "/emb/v2")
        await embed_texts(embedder)
        await embedder.aclose()
        assert stand_in.requests[0].path == "/emb/v2/v1/embeddings"


async def test_a_redirect_is_not_followed() -> None:
    with EmbeddingsStandIn(8) as stand_in, EmbeddingsStandIn(8) as elsewhere:
        stand_in.queue(
            Scripted(status=302, headers=(("Location", elsewhere.url + "/v1/embeddings"),))
        )
        embedder = http_embedder(stand_in.url)
        with pytest.raises(EmbeddingsFailed) as info:
            await embed_texts(embedder)
        await embedder.aclose()
        assert info.value.reason == "rejected"
        assert len(stand_in.requests) == 1
        assert elsewhere.requests == []


async def test_the_environment_is_not_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login someone password somesecret\n", encoding="utf-8")
    netrc.chmod(0o600)
    with EmbeddingsStandIn(8) as stand_in, EmbeddingsStandIn(8) as proxy:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.setenv(name, proxy.url)
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("NETRC", str(netrc))
        embedder = http_embedder(stand_in.url)
        await embed_texts(embedder)
        await embedder.aclose()
        assert len(stand_in.requests) == 1
        assert "authorization" not in stand_in.requests[0].headers
        assert proxy.requests == []


async def test_the_client_is_configured_for_a_single_endpoint() -> None:
    embedder = http_embedder("http://127.0.0.1:9")
    client = embedder._client  # a white-box check of the library settings
    assert client.follow_redirects is False
    assert client.trust_env is False
    assert client.timeout.connect is not None
    assert client.timeout.connect <= 5.0
    assert embedder._client._transport._pool._max_connections == 4  # type: ignore[attr-defined]
    await embedder.aclose()


async def test_the_adapter_refuses_what_the_guard_would_refuse() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        embedder = http_embedder(
            stand_in.url, embeddings_batch_size=2, embeddings_max_text_chars=10
        )
        for texts, purpose in (
            (("a", "b", "c"), "document"),
            (("x" * 11,), "document"),
            (("a",), "other"),
            ((), "document"),
            (["a"], "document"),
        ):
            with pytest.raises(EmbeddingInputError):
                await embedder.embed_batch(texts, purpose)  # type: ignore[arg-type]
        await embedder.aclose()
        assert stand_in.requests == []


async def test_a_request_body_over_the_bound_is_refused_before_sending() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        embedder = http_embedder(
            stand_in.url, embeddings_batch_size=4, embeddings_max_text_chars=100_000
        )
        texts = ("\x01" * 100_000,) * 4  # each control character is written as six bytes
        with pytest.raises(EmbeddingInputError):
            await embedder.embed_batch(texts, "document")
        await embedder.aclose()
        assert stand_in.requests == []


async def test_a_bad_space_is_a_config_error() -> None:
    settings = settings_for("http://127.0.0.1:9")
    for change in ({"embeddings_endpoint": None}, {"embeddings_model": None}):
        with pytest.raises(EmbeddingsConfigError):
            HttpEmbedder(settings.model_copy(update=change))
    with pytest.raises(EmbeddingsConfigError):
        HttpEmbedder(settings.model_copy(update={"embeddings_dimension": 0}))


async def test_close_is_idempotent() -> None:
    embedder = http_embedder("http://127.0.0.1:9")
    await embedder.aclose()
    await embedder.aclose()
    assert repr(embedder) == "<HttpEmbedder>"
