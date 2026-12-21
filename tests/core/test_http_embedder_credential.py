"""M08-1 criterion 6: the optional credential, a secret file read once. Synthetic values only."""

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.core.embeddings import EmbeddingsConfigError, EmbeddingsFailed
from brain.core.http_embedder import HttpEmbedder
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.core.embeddings_support import Sleeps, embed_texts, secret_dir, settings_for

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-6-SECRET"


CLIENT_LOGGERS = ("httpx", "httpcore", "httpcore.connection", "httpcore.http11")


@pytest.fixture(autouse=True)
def restore_logger_levels() -> Iterator[None]:
    """These tests set levels on the client library's loggers; put them back afterwards."""
    saved = {name: logging.getLogger(name).level for name in CLIENT_LOGGERS}
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


def embedder_with(
    url: str, directory: Path, ref: str = "embeddings_token", **extra: Any
) -> HttpEmbedder:
    settings = settings_for(url, secrets_dir=directory, embeddings_credential_ref=ref, **extra)
    return HttpEmbedder(settings, sleep=Sleeps())


async def test_the_stand_in_receives_the_bearer_header(tmp_path: Path) -> None:
    directory = secret_dir(tmp_path, "embeddings_token", CANARY)
    with EmbeddingsStandIn(8) as stand_in:
        embedder = embedder_with(stand_in.url, directory)
        await embed_texts(embedder)
        await embedder.aclose()
        assert stand_in.requests[0].headers["authorization"] == f"Bearer {CANARY}"


async def test_the_secret_is_read_once_at_construction(tmp_path: Path) -> None:
    directory = secret_dir(tmp_path, "embeddings_token", CANARY)
    with EmbeddingsStandIn(8) as stand_in:
        embedder = embedder_with(stand_in.url, directory)
        (directory / "embeddings_token").unlink()
        await embed_texts(embedder)
        await embedder.aclose()
        assert stand_in.requests[0].headers["authorization"] == f"Bearer {CANARY}"


async def test_the_secret_appears_nowhere(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    directory = secret_dir(tmp_path, "embeddings_token", CANARY)
    seen: list[str] = []
    scripts = [None, Scripted(status=500), Scripted(status=401), Scripted(delay=30.0)]
    for script in scripts:
        with EmbeddingsStandIn(8) as stand_in:
            if script is not None:
                stand_in.queue(script, times=2)
            embedder = embedder_with(
                stand_in.url, directory, embeddings_timeout_seconds=0.3, embeddings_max_attempts=2
            )
            try:
                await embed_texts(embedder)
            except EmbeddingsFailed as error:
                seen += [str(error), repr(error), repr(error.__cause__), repr(error.__context__)]
            seen += [
                repr(embedder),
                repr(settings_for(stand_in.url, embeddings_credential_ref="t")),
            ]
            await embedder.aclose()
    logs = " ".join(" ".join(str(v) for v in vars(r).values()) for r in caplog.records)
    out = capsys.readouterr()
    assert CANARY not in " ".join(seen) + logs + out.out + out.err
    assert "embeddings_token" not in " ".join(seen)
    assert "httpx" not in {r.name for r in caplog.records}


async def test_a_missing_secret_is_a_config_error_without_the_name(tmp_path: Path) -> None:
    directory = secret_dir(tmp_path, "other", "x")
    with pytest.raises(EmbeddingsConfigError) as info:
        embedder_with("http://127.0.0.1:9", directory, ref="missing_secret_name")
    assert "missing_secret_name" not in str(info.value) + repr(info.value)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


@pytest.mark.parametrize("value", ["", "bad value\nwith newline", "tab\x00nul", "\u00e5bc"])
async def test_an_unusable_secret_value_is_a_config_error(tmp_path: Path, value: str) -> None:
    directory = secret_dir(tmp_path, "embeddings_token", value)
    with pytest.raises(EmbeddingsConfigError) as info:
        embedder_with("http://127.0.0.1:9", directory)
    assert info.value.__context__ is None


async def test_a_symlink_out_of_the_secrets_directory_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_text(CANARY, encoding="utf-8")
    directory = tmp_path / "secrets"
    directory.mkdir()
    (directory / "embeddings_token").symlink_to(outside)
    with pytest.raises(EmbeddingsConfigError) as info:
        embedder_with("http://127.0.0.1:9", directory)
    assert CANARY not in str(info.value)


async def test_without_a_credential_there_is_no_header_and_no_file_is_read(tmp_path: Path) -> None:
    with EmbeddingsStandIn(8) as stand_in:
        embedder = HttpEmbedder(settings_for(stand_in.url, secrets_dir=tmp_path / "nowhere"))
        await embed_texts(embedder)
        await embedder.aclose()
        assert "authorization" not in stand_in.requests[0].headers


async def test_the_adapter_quiets_the_client_loggers() -> None:
    for name in CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG)
    embedder = HttpEmbedder(settings_for("http://127.0.0.1:9"))
    await embedder.aclose()
    for name in CLIENT_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
