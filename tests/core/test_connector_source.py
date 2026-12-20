"""``Source`` and the secret reader (M02-2 amendment 5): per-source settings travel on ``Source``; a
sentinel secret behind a ``*_ref`` never appears in a ``repr``, ``str`` or error message.

The secret files are synthetic and live in ``tmp_path``.
"""

from __future__ import annotations

import pickle
import traceback
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest

from brain.config import Settings
from brain.core.connector_api import (
    InvalidValue,
    Secret,
    SecretReader,
    SecretUnavailable,
    Source,
    SourceLimits,
)
from brain.core.secret_refs import file_secret_reader, is_secret_name, no_secrets

SENTINEL = "sentinel-secret-value-5e1f"


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700)
    (directory / "fake_token").write_text(SENTINEL + "\n")
    (directory / "empty_token").write_text("")
    return directory


@pytest.fixture
def reader(secrets_dir: Path) -> SecretReader:
    return file_secret_reader(Settings(secrets_dir=secrets_dir))


def source_with(reader: SecretReader, **config: Any) -> Source:
    return Source(uuid4(), "fake", config, reader)


def everything_said(*objects: object) -> str:
    return " ".join(f"{o!r} {o!s}" for o in objects)


def test_a_secret_is_read_through_a_ref_key(reader: SecretReader) -> None:
    source = source_with(reader, credential_ref="fake_token")
    secret = source.secret("credential_ref")
    assert secret.reveal() == SENTINEL


def test_no_repr_or_str_shows_the_secret(reader: SecretReader) -> None:
    source = source_with(reader, credential_ref="fake_token", base="synthetic")
    secret = source.secret("credential_ref")
    said = everything_said(source, reader, secret, source.config, source.limits)
    assert SENTINEL not in said
    assert "synthetic" not in repr(source)
    assert "fake_token" not in repr(source) + repr(reader) + repr(secret)


@pytest.mark.parametrize(
    ("config", "key"),
    [
        ({}, "credential_ref"),  # the ref is not set
        ({"credential_ref": "missing_token"}, "credential_ref"),  # no such file
        ({"credential_ref": "empty_token"}, "credential_ref"),  # an empty file
        ({"credential_ref": "../fake_token"}, "credential_ref"),  # invalid names
        ({"credential_ref": "a/b"}, "credential_ref"),
        ({"credential_ref": ""}, "credential_ref"),
        ({"credential_ref": SENTINEL + " with spaces"}, "credential_ref"),
        ({"credential_ref": 42}, "credential_ref"),
        ({"credential": "fake_token"}, "credential"),  # not a *_ref key
    ],
)
def test_every_reader_error_is_fixed_text(
    reader: SecretReader, config: dict[str, Any], key: str
) -> None:
    source = source_with(reader, **config)
    with pytest.raises(SecretUnavailable) as info:
        source.secret(key)
    rendered = "".join(traceback.format_exception(info.value))
    assert SENTINEL not in rendered
    assert "fake_token" not in str(info.value)
    assert "missing_token" not in str(info.value)
    assert info.value.__cause__ is None


def test_an_underlying_error_with_the_value_in_it_is_not_passed_on() -> None:
    def leaky(name: str) -> str:
        raise OSError(f"cannot parse {SENTINEL}")

    with pytest.raises(SecretUnavailable) as info:
        SecretReader(leaky).read("fake_token")
    assert SENTINEL not in "".join(traceback.format_exception(info.value))


@pytest.mark.parametrize("name", ["a b", "../x", "a/b", ".hidden", "", "x" * 129, "t\u043eken"])
def test_the_reader_checks_the_name_before_the_core_function_sees_it(name: str) -> None:
    seen: list[str] = []

    def permissive(asked: str) -> str:
        seen.append(asked)
        return SENTINEL

    with pytest.raises(SecretUnavailable):
        SecretReader(permissive).read(name)
    assert seen == []


def test_secrets_cannot_be_pickled(reader: SecretReader) -> None:
    secret = reader.read("fake_token")
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(TypeError):
        pickle.dumps(reader)


def test_a_secret_has_no_dict_to_dump() -> None:
    secret = Secret(SENTINEL)
    assert not hasattr(secret, "__dict__")


def test_no_secrets_refuses_every_read() -> None:
    with pytest.raises(SecretUnavailable):
        no_secrets().read("fake_token")


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("fake_token", True),
        ("github-app.key", True),
        ("a", True),
        ("", False),
        (".", False),
        ("..", False),
        ("a..b", False),
        ("a/b", False),
        ("a\\b", False),
        ("a\x00b", False),
        ("a b", False),
        (".hidden", False),
        ("x" * 129, False),
        ("t\u043eken", False),
        (None, False),
    ],
)
def test_secret_names(name: Any, ok: bool) -> None:
    assert is_secret_name(name) is ok


# --- Source ---------------------------------------------------------------------------------------


def test_config_is_a_read_only_deep_copy() -> None:
    config: dict[str, Any] = {"nested": {"list": [1, {"k": "v"}]}, "flag": True}
    source = Source(uuid4(), "fake", config, no_secrets())
    config["nested"]["list"].append(2)
    assert isinstance(source.config, MappingProxyType)
    assert source.config["nested"]["list"] == (1, {"k": "v"})
    with pytest.raises(TypeError):
        source.config["flag"] = False  # type: ignore[index]
    with pytest.raises(TypeError):
        source.config["nested"]["list"][1]["k"] = "w"


def test_limits_have_a_default_and_are_validated() -> None:
    assert Source(uuid4(), "fake", {}, no_secrets()).limits.max_item_bytes > 0
    with pytest.raises(InvalidValue):
        SourceLimits(0)
    with pytest.raises(InvalidValue):
        SourceLimits(True)


@pytest.mark.parametrize(
    "args",
    [
        ("not-a-uuid", "fake", {}, no_secrets()),
        (uuid4(), "", {}, no_secrets()),
        (uuid4(), "fake", [], no_secrets()),
        (uuid4(), "fake", {}, lambda name: SENTINEL),
        (uuid4(), "fake", {1: "a"}, no_secrets()),
        (uuid4(), "fake", {"a": object()}, no_secrets()),
    ],
)
def test_invalid_sources_are_refused(args: tuple[Any, ...]) -> None:
    with pytest.raises(InvalidValue):
        Source(*args)
