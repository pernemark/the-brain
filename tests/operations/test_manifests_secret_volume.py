"""The platform's secret readers on the layout of a secret volume (M12-11 criterion 7): the files
are symlinks into ``..data``, itself a symlink to a dated directory, and a new value arrives by
moving ``..data``. Synthetic values only; no service."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from brain.config import Settings
from brain.core.caller_tokens import CallerTokenAuthenticator
from brain.core.db import connection_kwargs
from brain.core.identity import AuthenticationFailed, authenticate
from brain.core.operator_token import OPERATOR_MCP_TOKEN_SECRET, OperatorTokenAuthenticator
from brain.core.s3_content_store import S3ContentStore
from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES
from brain.core.secret_refs import file_secret_reader, settings_secret
from brain.search.search_credential import credential


class SecretVolume:
    """A directory as the kubelet writes it for a Secret or a projected volume."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._generation = 0
        path.mkdir()

    def write(self, values: Mapping[str, str]) -> None:
        self._generation += 1
        dated = self.path / f"..2026_01_01_00_00_00.{self._generation}"
        dated.mkdir()
        for name, value in values.items():
            (dated / name).write_text(value)
            (dated / name).chmod(0o440)
        previous = self.path / "..data"
        replaced = previous.resolve() if previous.is_symlink() else None
        os.symlink(dated.name, self.path / "..data_tmp")
        os.replace(self.path / "..data_tmp", previous)
        for name in values:
            if not (self.path / name).is_symlink():
                os.symlink(f"..data/{name}", self.path / name)
        if replaced is not None:
            shutil.rmtree(replaced)


def values(generation: str) -> dict[str, str]:
    names = sorted(PLATFORM_SECRET_NAMES | {"github_token", "embeddings_key"})
    made = {name: f"synthetic-{generation}-{name}-0123456789abcdef" for name in names}
    # The file of the callers holds the digest of a token and a name, not a value that is read back.
    token = caller_token(generation).encode()
    made["caller_tokens"] = f"{hashlib.sha256(token).hexdigest()} reader\n"
    return made


def caller_token(generation: str) -> str:
    return f"synthetic-{generation}-caller-0123456789abcdef"


@pytest.fixture
def volume(tmp_path: Path) -> SecretVolume:
    made = SecretVolume(tmp_path / "secrets")
    made.write(values("first"))
    assert (made.path / "database_password").is_symlink()  # the layout under test
    return made


def read_all(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Each secret but the tokens that are compared, as the platform's own reader of it gives it."""
    client: dict[str, Any] = {}
    monkeypatch.setattr("boto3.client", lambda _service, **kwargs: client.update(kwargs))
    S3ContentStore(settings, lambda: pytest.fail("no database"))
    search = settings.model_copy(
        update={"search_url": "https://search.example:9200", "search_username": "reader"}
    )
    basic = credential(search)
    assert basic is not None
    request = next(basic.auth_flow(httpx.Request("GET", "https://search.example:9200/")))
    pair = base64.b64decode(request.headers["Authorization"].removeprefix("Basic ")).decode()
    source = file_secret_reader(settings, source_id=uuid4(), bound=frozenset({"github_token"}))
    return {
        "database_password": connection_kwargs(settings)["password"],
        "content_store_access_key": client["aws_access_key_id"],
        "content_store_secret_key": client["aws_secret_access_key"],
        "search_password": pair.removeprefix("reader:"),
        "github_token": source.read("github_token").reveal(),
        "embeddings_key": settings_secret(settings, "embeddings_key").reveal(),
    }


async def accepts(
    operator: OperatorTokenAuthenticator | CallerTokenAuthenticator, token: str
) -> bool:
    try:
        await authenticate(operator, token, now=lambda: datetime.now(UTC), timeout_seconds=10)
    except AuthenticationFailed:
        return False
    return True


@pytest.mark.anyio
async def test_every_reader_follows_the_volume_and_its_rotation(
    volume: SecretVolume, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(secrets_dir=volume.path)
    operators = {
        "operator_token": OperatorTokenAuthenticator(settings),
        "operator_mcp_token": OperatorTokenAuthenticator(
            settings, secret=OPERATOR_MCP_TOKEN_SECRET, name="operator-mcp"
        ),
    }
    callers = CallerTokenAuthenticator(settings)
    first, second = values("first"), values("second")
    compared = {*operators, "caller_tokens"}  # these compare a presented token instead

    expected = {name: value for name, value in first.items() if name not in compared}
    assert read_all(settings, monkeypatch) == expected
    for name, operator in operators.items():
        assert await accepts(operator, first[name])
    assert await accepts(callers, caller_token("first"))

    volume.write(second)
    expected = {name: value for name, value in second.items() if name not in compared}
    assert read_all(settings, monkeypatch) == expected
    for name, operator in operators.items():
        assert await accepts(operator, second[name])
        assert not await accepts(operator, first[name])
    assert await accepts(callers, caller_token("second"))
    assert not await accepts(callers, caller_token("first"))
