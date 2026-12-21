import contextlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from brain.config import Settings
from brain.testing import services
from tests.core.content_store_support import (
    S3Backdoor,
    new_bucket_name,
    settings_for,
    write_secrets,
)


@dataclass(frozen=True)
class S3Env:
    """The real store of this test session: its settings (credentials as files) and back door."""

    settings: Settings
    secrets_dir: Path
    endpoint: str
    backdoor: S3Backdoor


@pytest.fixture(scope="session")
def s3_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[S3Env]:
    """A bucket of this session on the store named by ``BRAIN_TEST_S3_*``, removed afterwards.

    Skips locally and fails in CI when a variable is missing (``brain.testing.services``).
    """
    endpoint = services.require(services.S3_ENDPOINT)
    access_key = services.require(services.S3_ACCESS_KEY)
    secret_key = services.require(services.S3_SECRET_KEY)
    secrets_dir = write_secrets(tmp_path_factory.mktemp("store-secrets"), access_key, secret_key)
    bucket = new_bucket_name()
    settings = settings_for(secrets_dir, endpoint, bucket)
    backdoor = S3Backdoor(endpoint, bucket)
    backdoor.create_bucket()
    yield S3Env(settings, secrets_dir, endpoint, backdoor)
    with contextlib.suppress(Exception):
        backdoor.drop_bucket()
