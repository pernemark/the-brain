"""``Source`` and the secret reader (M02-2 amendment 5): per-source settings travel on ``Source``; a
sentinel secret behind a ``*_ref`` never appears in a ``repr``, ``str`` or error message.

The containment tests run through the engine's bound reader (``file_secret_reader(..., bound=...)``,
M12-7 criterion 7) with the names bound. The secret files are synthetic and live in ``tmp_path``.
"""

from __future__ import annotations

import os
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
from brain.core.secret_names_policy import is_secret_name
from brain.core.secret_refs import (
    MAX_SECRET_BYTES,
    file_secret_reader,
    no_secrets,
    read_secret_file,
)

SENTINEL = "sentinel-secret-value-5e1f"


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700)
    (directory / "fake_token").write_text(SENTINEL + "\n")
    (directory / "empty_token").write_text("")
    return directory


# Every name these tests read, bound: containment is then the file reader's alone.
BOUND = frozenset(
    {
        "fake_token",
        "empty_token",
        "missing_token",
        "other_token",
        "link_token",
        "k8s_token",
        "big_token",
        "max_token",
        "dir_token",
        "fifo_token",
    }
)


def bound_reader(secrets_dir: Path, bound: frozenset[str] = BOUND) -> SecretReader:
    settings = Settings(secrets_dir=secrets_dir)
    return file_secret_reader(settings, source_id=uuid4(), bound=bound)


@pytest.fixture
def reader(secrets_dir: Path) -> SecretReader:
    return bound_reader(secrets_dir)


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


# --- scope, symlinks, size (security review 3) ----------------------------------------------------


def test_a_source_reads_only_the_secrets_its_config_names(secrets_dir: Path) -> None:
    (secrets_dir / "other_token").write_text("sentinel-of-another-source\n")
    reader = bound_reader(secrets_dir)
    mine = source_with(reader, credential_ref="fake_token", sites=[{"site_ref": "other_ok"}])
    assert mine.secret("credential_ref").reveal() == SENTINEL
    with pytest.raises(SecretUnavailable) as info:
        mine.secrets.read("other_token")  # another source's secret, by name
    assert "sentinel-of-another-source" not in "".join(traceback.format_exception(info.value))
    other = source_with(reader, credential_ref="other_token")
    assert other.secret("credential_ref").reveal() == "sentinel-of-another-source"
    with pytest.raises(SecretUnavailable):
        other.secrets.read("fake_token")


def test_nested_refs_are_in_scope_and_upper_case_refs_are_not(secrets_dir: Path) -> None:
    reader = bound_reader(secrets_dir)
    nested = source_with(reader, sites=[{"credential_ref": "fake_token"}])
    assert nested.secrets.read("fake_token").reveal() == SENTINEL
    upper = source_with(reader, Token_REF="fake_token")
    with pytest.raises(SecretUnavailable):
        upper.secret("Token_REF")
    with pytest.raises(SecretUnavailable):
        upper.secrets.read("fake_token")


def test_scoping_never_widens() -> None:
    reader = SecretReader(lambda name: SENTINEL).scoped(frozenset({"a"}))
    widened = reader.scoped(frozenset({"a", "b"}))
    assert widened.read("a").reveal() == SENTINEL
    with pytest.raises(SecretUnavailable):
        widened.read("b")


def test_a_symlink_leaving_the_directory_is_refused(tmp_path: Path, secrets_dir: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_text(SENTINEL)
    (secrets_dir / "link_token").symlink_to(outside)
    source = source_with(bound_reader(secrets_dir), credential_ref="link_token")
    with pytest.raises(SecretUnavailable) as info:
        source.secret("credential_ref")
    assert SENTINEL not in "".join(traceback.format_exception(info.value))


def test_a_symlink_inside_the_directory_is_read(secrets_dir: Path) -> None:
    """Kubernetes mounts secret files as symlinks into ``..data`` inside the same directory."""
    data = secrets_dir / "..data"
    data.mkdir()
    (data / "k8s_token").write_text("inside\n")
    (secrets_dir / "k8s_token").symlink_to(Path("..data") / "k8s_token")
    source = source_with(bound_reader(secrets_dir), credential_ref="k8s_token")
    assert source.secret("credential_ref").reveal() == "inside"


def test_an_oversized_secret_is_refused(secrets_dir: Path) -> None:
    (secrets_dir / "big_token").write_text(SENTINEL + "x" * MAX_SECRET_BYTES)
    (secrets_dir / "max_token").write_text("y" * MAX_SECRET_BYTES)
    reader = bound_reader(secrets_dir)
    big = source_with(reader, credential_ref="big_token")
    with pytest.raises(SecretUnavailable) as info:
        big.secret("credential_ref")
    assert SENTINEL not in "".join(traceback.format_exception(info.value))
    at_cap = source_with(reader, credential_ref="max_token")
    assert len(at_cap.secret("credential_ref").reveal()) == MAX_SECRET_BYTES


def test_a_directory_or_fifo_is_refused(secrets_dir: Path) -> None:
    (secrets_dir / "dir_token").mkdir()
    os.mkfifo(secrets_dir / "fifo_token")
    reader = bound_reader(secrets_dir)
    for name in ("dir_token", "fifo_token"):
        with pytest.raises(SecretUnavailable):
            source_with(reader, credential_ref=name).secret("credential_ref")


def test_a_non_regular_file_is_never_opened(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening a FIFO or a device can block or have side effects: it is refused before open."""
    (secrets_dir / "dir_token").mkdir()
    os.mkfifo(secrets_dir / "fifo_token")
    opened: list[object] = []
    real_open = os.open

    def spy(path: Any, *args: Any, **kwargs: Any) -> int:
        opened.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy)
    for name in ("dir_token", "fifo_token"):
        with pytest.raises(ValueError, match="regular file"):
            read_secret_file(secrets_dir, name)
    assert opened == []


def test_read_secret_file_refuses_names_itself(secrets_dir: Path) -> None:
    with pytest.raises(ValueError, match="invalid secret name"):
        read_secret_file(secrets_dir, "../fake_token")
    assert read_secret_file(secrets_dir, "fake_token") == SENTINEL


# --- M12-7 criteria 4 and 7: the bound reader and the Kubernetes secret-volume layout ---------


def test_the_bound_reader_refuses_an_unbound_name_before_any_filesystem_call(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation 4: a read function that checks nothing opens ``fake_token`` through ``_read``."""
    from brain.core import secret_refs

    calls: list[str] = []
    real = secret_refs.read_secret_file

    def spy(directory: Path, name: str) -> str:
        calls.append(name)
        return real(directory, name)

    monkeypatch.setattr(secret_refs, "read_secret_file", spy)
    reader = bound_reader(secrets_dir, frozenset({"other_token"}))
    for read in (reader.read, reader._read, reader.scoped(frozenset({"fake_token"}))._read):
        with pytest.raises(SecretUnavailable) as info:
            read("fake_token")
        assert str(info.value) == secret_refs.NOT_BOUND
    assert calls == []


@pytest.mark.parametrize(
    "name", ["database_password", "content_store_access_key", "content_store_secret_key"]
)
def test_the_bound_reader_never_reads_a_platform_secret(secrets_dir: Path, name: str) -> None:
    (secrets_dir / name).write_text(SENTINEL)
    reader = bound_reader(secrets_dir, frozenset({name}))
    for read in (reader.read, reader._read):
        with pytest.raises(SecretUnavailable) as info:
            read(name)
        assert SENTINEL not in "".join(traceback.format_exception(info.value))


def test_the_settings_named_credential_is_a_platform_secret(secrets_dir: Path) -> None:
    from brain.core.secret_refs import settings_secret

    settings = Settings(secrets_dir=secrets_dir, embeddings_credential_ref="fake_token")
    reader = file_secret_reader(settings, source_id=uuid4(), bound=frozenset({"fake_token"}))
    with pytest.raises(SecretUnavailable):
        reader._read("fake_token")
    assert settings_secret(settings, "fake_token").reveal() == SENTINEL
    (secrets_dir / "database_password").write_text(SENTINEL)
    with pytest.raises(SecretUnavailable):
        settings_secret(settings, "database_password")


def kubernetes_volume(directory: Path, stamp: str, values: dict[str, str]) -> None:
    """The layout of a Kubernetes secret volume: ``..<stamp>/<name>`` holds the value, ``..data``
    links to the timestamp directory, ``<name>`` links to ``..data/<name>``. A rotation writes a
    new timestamp directory and replaces ``..data`` atomically (``os.replace`` of a new link)."""
    target = directory / f"..{stamp}"
    target.mkdir()
    for name, value in values.items():
        (target / name).write_text(value + "\n")
    staging = directory / "..data_tmp"
    staging.symlink_to(target.name)
    os.replace(staging, directory / "..data")
    for name in values:
        if not (directory / name).is_symlink():
            (directory / name).symlink_to(Path("..data") / name)


def test_the_kubernetes_layout_is_read_and_follows_a_rotation(tmp_path: Path) -> None:
    directory = tmp_path / "volume"
    directory.mkdir()
    kubernetes_volume(directory, "2026_12_21_00_00_00.000000001", {"k8s_token": "first"})
    reader = bound_reader(directory, frozenset({"k8s_token"}))
    source = source_with(reader, credential_ref="k8s_token")
    assert source.secret("credential_ref").reveal() == "first"
    kubernetes_volume(directory, "2026_12_21_01_00_00.000000002", {"k8s_token": "second"})
    assert source.secret("credential_ref").reveal() == "second"


@pytest.mark.parametrize("name", ["..data", "..2026_12_21_00_00_00.000000001"])
def test_the_kubernetes_directories_are_refused_as_names(tmp_path: Path, name: str) -> None:
    directory = tmp_path / "volume"
    directory.mkdir()
    kubernetes_volume(directory, "2026_12_21_00_00_00.000000001", {"k8s_token": "first"})
    reader = bound_reader(directory, frozenset({name, "k8s_token"}))
    with pytest.raises(SecretUnavailable):
        reader.read(name)
    with pytest.raises(SecretUnavailable):
        reader._read(name)


def test_a_bound_name_linking_outside_the_directory_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "volume"
    directory.mkdir()
    kubernetes_volume(directory, "2026_12_21_00_00_00.000000001", {"k8s_token": "first"})
    outside = tmp_path / "outside"
    outside.write_text(SENTINEL)
    (directory / "link_token").symlink_to(outside)
    reader = bound_reader(directory, frozenset({"link_token"}))
    with pytest.raises(SecretUnavailable) as info:
        reader.read("link_token")
    assert SENTINEL not in "".join(traceback.format_exception(info.value))


def test_a_bound_name_linking_to_another_file_inside_the_directory_is_read(
    tmp_path: Path,
) -> None:
    """As built: the directory and its links are the operator's, like the binding, so a bound
    name that links to another file inside the directory is read. The decision on intermediate
    symlinks stays with M12-11 (``docs/status.md``, "Follow-ups"); changing it must change this
    test deliberately."""
    directory = tmp_path / "volume"
    directory.mkdir()
    kubernetes_volume(directory, "2026_12_21_00_00_00.000000001", {"k8s_token": "first"})
    (directory / "alias_token").symlink_to("k8s_token")
    reader = bound_reader(directory, frozenset({"alias_token"}))
    assert reader.read("alias_token").reveal() == "first"
    with pytest.raises(SecretUnavailable):
        reader.read("k8s_token")  # the target's own name is not bound
