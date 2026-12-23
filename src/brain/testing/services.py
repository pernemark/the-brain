"""Addresses of the real services the backend tests use, from ``BRAIN_TEST_*`` variables.

A test that needs a variable calls :func:`require`. When the variable is missing the test is
skipped locally and fails when ``CI=true`` (AGENTS.md, "Tests"), so a CI run can never pass by
silently skipping the real-service tests. Values are never printed or put in a failure message.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import pytest

from brain.testing.netguard import NetworkAccessBlocked, check_conninfo, is_loopback_host

DATABASE_URL = "BRAIN_TEST_DATABASE_URL"
OPENSEARCH_URL = "BRAIN_TEST_OPENSEARCH_URL"
S3_ENDPOINT = "BRAIN_TEST_S3_ENDPOINT"
S3_ACCESS_KEY = "BRAIN_TEST_S3_ACCESS_KEY"
S3_SECRET_KEY = "BRAIN_TEST_S3_SECRET_KEY"

ALL_VARIABLES = (DATABASE_URL, OPENSEARCH_URL, S3_ENDPOINT, S3_ACCESS_KEY, S3_SECRET_KEY)

# The Samba, Tika, Zoekt and secured OpenSearch stand-ins (docs/developer-commands.md). A password
# is never a variable: SMB_PASSWORD_FILE names a file, read by smb_password().
SMB_HOST = "BRAIN_TEST_SMB_HOST"
SMB_PORT = "BRAIN_TEST_SMB_PORT"
SMB_SHARE = "BRAIN_TEST_SMB_SHARE"
SMB_USER = "BRAIN_TEST_SMB_USER"
SMB_PASSWORD_FILE = "BRAIN_TEST_SMB_PASSWORD_FILE"
TIKA_URL = "BRAIN_TEST_TIKA_URL"
ZOEKT_URL = "BRAIN_TEST_ZOEKT_URL"
ZOEKT_INDEX_DIR = "BRAIN_TEST_ZOEKT_INDEX_DIR"
# OpenSearch with its security plugin on (M08-11): https, a synthetic CA, a password FILE.
OPENSEARCH_SECURE_URL = "BRAIN_TEST_OPENSEARCH_SECURE_URL"
OPENSEARCH_SECURE_CA_FILE = "BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE"
OPENSEARCH_SECURE_USERNAME = "BRAIN_TEST_OPENSEARCH_SECURE_USERNAME"
OPENSEARCH_SECURE_PASSWORD_FILE = "BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE"

STAND_IN_VARIABLES = (
    SMB_HOST,
    SMB_PORT,
    SMB_SHARE,
    SMB_USER,
    SMB_PASSWORD_FILE,
    TIKA_URL,
    ZOEKT_URL,
    ZOEKT_INDEX_DIR,
    OPENSEARCH_SECURE_URL,
    OPENSEARCH_SECURE_CA_FILE,
    OPENSEARCH_SECURE_USERNAME,
    OPENSEARCH_SECURE_PASSWORD_FILE,
)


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


def smb_host(env: Mapping[str, str] | None = None) -> str:
    """``BRAIN_TEST_SMB_HOST``, checked to be a loopback IP literal.

    The SMB client's sockets may not pass through the Python socket guard, so the address is
    checked here, as :func:`database_url` does for PostgreSQL. Raises ``NetworkAccessBlocked``
    (before any connection, without resolving a name and without the value in the message) for
    a name or a non-loopback address. A missing variable skips or fails as in :func:`require`.
    """
    host = require(SMB_HOST, env)
    if not is_loopback_host(host):
        raise NetworkAccessBlocked(f"network access blocked: {SMB_HOST} is not a loopback address")
    return host


def smb_password(env: Mapping[str, str] | None = None) -> str:
    """The SMB test account's password, read from the file ``BRAIN_TEST_SMB_PASSWORD_FILE`` names.

    One trailing newline is removed. A missing variable skips or fails as in :func:`require`. A
    missing, unreadable, non-UTF-8 or empty file always fails the test (the variable says the
    service is there), with a message naming the variable and the kind of problem, never the
    path or any content. The read happens inside ``try`` and the failure is raised after it, so
    no exception carries the file's bytes in its text, ``__cause__`` or ``__context__``.
    """
    path = require(SMB_PASSWORD_FILE, env)
    problem = ""
    password = ""
    try:
        raw = Path(path).read_bytes()
    except (OSError, ValueError):
        problem = "cannot be read"
    else:
        try:
            password = raw.decode("utf-8")
        except UnicodeDecodeError:
            problem = "is not UTF-8"
        else:
            password = password.removesuffix("\n")
            if password == "":
                problem = "is empty"
    if problem:
        pytest.fail(f"{SMB_PASSWORD_FILE}: the file {problem}", pytrace=False)
    return password
