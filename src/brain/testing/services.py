"""Addresses of the real services the backend tests use, from ``BRAIN_TEST_*`` variables.

A test that needs a variable calls :func:`require`. When the variable is missing the test is
skipped locally and fails when ``CI=true`` (AGENTS.md, "Tests"), so a CI run can never pass by
silently skipping the real-service tests. Values are never printed or put in a failure message.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

import pytest

from brain.testing.netguard import check_conninfo

DATABASE_URL = "BRAIN_TEST_DATABASE_URL"
OPENSEARCH_URL = "BRAIN_TEST_OPENSEARCH_URL"
S3_ENDPOINT = "BRAIN_TEST_S3_ENDPOINT"
S3_ACCESS_KEY = "BRAIN_TEST_S3_ACCESS_KEY"
S3_SECRET_KEY = "BRAIN_TEST_S3_SECRET_KEY"

ALL_VARIABLES = (DATABASE_URL, OPENSEARCH_URL, S3_ENDPOINT, S3_ACCESS_KEY, S3_SECRET_KEY)


def in_ci(env: Mapping[str, str] | None = None) -> bool:
    """True when ``CI`` is ``true`` (any case), as GitHub Actions sets it."""
    source = os.environ if env is None else env
    return source.get("CI", "").strip().lower() == "true"


def get(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """The variable's value, or None when it is unset or empty."""
    source = os.environ if env is None else env
    return source.get(name) or None


def require(name: str, env: Mapping[str, str] | None = None) -> str:
    """The variable's value; skip the test when missing locally, fail it when ``CI=true``."""
    value = get(name, env)
    if value is not None:
        return value
    message = f"{name} is not set (see docs/developer-commands.md)"
    if in_ci(env):
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


def database_url(env: Mapping[str, str] | None = None) -> str:
    """``BRAIN_TEST_DATABASE_URL``, checked to name only a local PostgreSQL.

    The network guard cannot see libpq's sockets, so every test connection that takes its target
    from this variable goes through here. Raises ``NetworkAccessBlocked`` (before any connection
    and without resolving a name) when a host is not a loopback IP literal or a Unix-socket
    directory. A missing variable skips or fails as in :func:`require`.
    """
    return check_conninfo(require(DATABASE_URL, env))
