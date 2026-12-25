"""Where a secret name is read from, and by which source (M13-2 criteria 2, 3 (the reader alone), 7
and 9; decisions 2, 3, 4, 8 and 10), on the real filesystem. Synthetic values only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core.connector_api import SecretUnavailable
from brain.core.secret_refs import (
    NOT_BOUND,
    file_secret_reader,
    read_secret_file,
    read_source_secret_file,
    settings_secret,
)
from brain.core.source_secret_names_policy import source_secret_name
from tests.core.source_secret_support import (
    SOURCE_A,
    SOURCE_B,
    entered,
    reader_of,
    record_filesystem_calls,
    two_directories,
    value_of,
)

OWN = source_secret_name(SOURCE_A, "token")
FOREIGN = source_secret_name(SOURCE_B, "token")
UNREADABLE = "the secret is missing or unreadable"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Every name is in both directories, with a value that tells which."""
    made = two_directories(tmp_path)
    for name in (OWN, FOREIGN, "ordinary", "ui.x"):
        (tmp_path / "secrets" / name).write_text(f"synthetic-operator-{name}\n")
        (tmp_path / "entered" / name).write_text(f"synthetic-entered-{name}\n")
    return made


def refused(settings: Settings, source_id: UUID, name: str) -> str:
    """The error text of a read through the reader and through its read function, both bound."""
    reader = reader_of(settings, source_id, name)
    texts = set()
    for read in (reader.read, reader._read):
        with pytest.raises(SecretUnavailable) as info:
            read(name)
        texts.add(str(info.value))
    (text,) = texts
    return text


# --- criterion 2: the name decides the directory -----------------------------------------------


def test_the_name_alone_decides_the_directory(settings: Settings) -> None:
    reader = reader_of(settings, SOURCE_A, OWN, "ordinary")
    assert reader.read(OWN).reveal() == f"synthetic-entered-{OWN}"
    assert reader.read("ordinary").reveal() == "synthetic-operator-ordinary"


def test_a_name_only_in_the_other_directory_is_unavailable(
    settings: Settings, tmp_path: Path
) -> None:
    (tmp_path / "entered" / OWN).unlink()
    (tmp_path / "secrets" / "ordinary").unlink()
    reader = reader_of(settings, SOURCE_A, OWN, "ordinary")
    for name in (OWN, "ordinary"):
        with pytest.raises(SecretUnavailable) as info:
            reader.read(name)
        assert str(info.value) == UNREADABLE


def test_neither_file_function_reads_the_other_kind_of_name(
    settings: Settings, tmp_path: Path
) -> None:
    for name in (OWN, "ui.x"):
        with pytest.raises(ValueError, match="invalid secret name"):
            read_secret_file(tmp_path / "secrets", name)
    for name in ("ordinary", "ui.x", FOREIGN):
        with pytest.raises(ValueError, match="not an entered credential of this source"):
            read_source_secret_file(settings, SOURCE_A, name)


@pytest.mark.parametrize("target", [OWN, "ui.x"])
def test_a_link_to_a_file_with_a_reserved_name_is_refused(
    settings: Settings, tmp_path: Path, target: str
) -> None:
    """Also one through a directory inside, and one that leads there by another link. A link to any
    other file is read, as Kubernetes makes them (criterion 8 of M12-66)."""
    secrets = tmp_path / "secrets"
    (secrets / "..data").mkdir()
    for place in (secrets, secrets / "..data"):
        (place / target).write_text("synthetic-reserved")
        (place / "plain").write_text("synthetic-plain")
    for name, leads_to in {
        "direct": target,
        "inside": f"..data/{target}",
        "twice": "direct",
        "fine": "..data/plain",
    }.items():
        (secrets / name).symlink_to(leads_to)
    reader = reader_of(settings, SOURCE_A, "direct", "inside", "twice", "fine")
    for name in ("direct", "inside", "twice"):
        with pytest.raises(ValueError, match="resolves to a reserved name"):
            read_secret_file(secrets, name)
        with pytest.raises(SecretUnavailable) as info:
            reader.read(name)
        assert str(info.value) == UNREADABLE
    assert reader.read("fine").reveal() == "synthetic-plain"


@pytest.mark.parametrize("name", [OWN, "ui.x"])
def test_a_platform_setting_never_reads_a_reserved_name(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    calls = record_filesystem_calls(monkeypatch)
    with pytest.raises(SecretUnavailable) as info:
        settings_secret(settings, name)
    monkeypatch.undo()
    assert str(info.value) == NOT_BOUND
    assert calls == []


def test_an_entered_credential_a_setting_names_is_no_source_secret(settings: Settings) -> None:
    named = settings.model_copy(update={"embeddings_credential_ref": OWN})
    assert refused(named, SOURCE_A, OWN) == NOT_BOUND


# --- criterion 3: the reader alone refuses another source's name -------------------------------


@pytest.mark.parametrize(
    "name", [FOREIGN, "ui.x", OWN.replace(".token", ".to.ken"), OWN.upper().replace("UI", "ui")]
)
def test_the_reader_refuses_a_name_of_another_source_before_the_filesystem(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    calls = record_filesystem_calls(monkeypatch)
    text = refused(settings, SOURCE_A, name)
    monkeypatch.undo()
    assert text == NOT_BOUND
    assert calls == []


def test_the_spy_sees_a_read_that_is_allowed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = record_filesystem_calls(monkeypatch)
    value_of(settings, SOURCE_A, "token")
    monkeypatch.undo()
    assert {"resolve", "stat", "open"} <= set(calls)


def test_an_own_name_that_is_not_bound_is_refused(settings: Settings) -> None:
    reader = reader_of(settings, SOURCE_A, "ordinary")
    for read in (reader.read, reader._read):
        with pytest.raises(SecretUnavailable) as info:
            read(OWN)
        assert str(info.value) == NOT_BOUND


def test_a_reader_without_a_real_source_id_reads_no_entered_credential(settings: Settings) -> None:
    reader = file_secret_reader(
        settings,
        source_id=str(SOURCE_A),  # type: ignore[arg-type]
        bound=frozenset({OWN}),
    )
    with pytest.raises(SecretUnavailable):
        reader.read(OWN)


# --- criterion 7: symlinks and odd files at the name -------------------------------------------


@pytest.mark.parametrize("case", ["outside", "another source", "inside", "missing"])
def test_the_reader_follows_no_symlink(settings: Settings, tmp_path: Path, case: str) -> None:
    targets = {
        "outside": tmp_path / "secrets" / "ordinary",
        "another source": Path(FOREIGN),
        "inside": Path("..data") / OWN,
        "missing": Path("absent"),
    }
    (tmp_path / "entered" / "..data").mkdir()
    (tmp_path / "entered" / "..data" / OWN).write_text("synthetic-linked")
    target = entered(settings, SOURCE_A, "token")
    target.unlink()
    target.symlink_to(targets[case])
    with pytest.raises(SecretUnavailable) as info:
        value_of(settings, SOURCE_A, "token")
    assert str(info.value) == UNREADABLE


def test_a_symlink_swapped_in_after_the_check_is_not_followed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``O_NOFOLLOW``, not only the check: the file becomes a link between the two calls."""
    target = entered(settings, SOURCE_A, "token")
    real = os.stat

    def swapping(path: Any, **kwargs: Any) -> os.stat_result:
        found = real(path, **kwargs)
        if path == OWN:
            target.unlink()
            target.symlink_to(FOREIGN)
        return found

    monkeypatch.setattr(os, "stat", swapping)
    with pytest.raises(SecretUnavailable):
        value_of(settings, SOURCE_A, "token")


@pytest.mark.parametrize("case", ["fifo", "directory", "empty", "oversized", "not utf-8"])
def test_an_odd_file_is_unavailable_and_never_blocks(settings: Settings, case: str) -> None:
    target = entered(settings, SOURCE_A, "token")
    target.unlink()
    if case == "fifo":
        os.mkfifo(target)
    elif case == "directory":
        target.mkdir()
    else:
        target.write_bytes({"empty": b"", "oversized": b"x" * 65_537}.get(case, b"\xff\xfe"))
    with pytest.raises(SecretUnavailable):
        value_of(settings, SOURCE_A, "token")


# --- criterion 9: the directory at use ---------------------------------------------------------


@pytest.mark.parametrize("case", ["unset", "missing", "file", "relative"])
def test_without_the_directory_only_ordinary_secrets_are_read(
    settings: Settings, tmp_path: Path, case: str
) -> None:
    (tmp_path / "plain").write_text("x")
    directory = {
        "unset": None,
        "missing": tmp_path / "absent",
        "file": tmp_path / "plain",
        "relative": Path("entered"),
    }[case]
    changed = settings.model_copy(update={"source_secrets_dir": directory})
    reader = reader_of(changed, SOURCE_A, OWN, "ordinary")
    with pytest.raises(SecretUnavailable) as info:
        reader.read(OWN)
    assert str(info.value) == UNREADABLE
    assert reader.read("ordinary").reveal() == "synthetic-operator-ordinary"
    assert not (tmp_path / "absent").exists()  # never created


@pytest.mark.parametrize("case", ["the same", "inside", "around"])
def test_a_symlink_that_makes_the_two_overlap_is_refused_at_use(tmp_path: Path, case: str) -> None:
    secrets_dir = tmp_path / "a" / "secrets"
    (secrets_dir / "sub").mkdir(parents=True)
    real = {"the same": secrets_dir, "inside": secrets_dir / "sub", "around": tmp_path / "a"}[case]
    (real / OWN).write_text("synthetic-overlap")
    link = tmp_path / "link"
    link.symlink_to(real)
    settings = Settings(secrets_dir=secrets_dir, source_secrets_dir=link)  # apart as configured
    with pytest.raises(SecretUnavailable):
        value_of(settings, SOURCE_A, "token")


def test_a_symlinked_directory_that_is_apart_is_used(settings: Settings, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "entered")
    linked = settings.model_copy(update={"source_secrets_dir": link})
    assert value_of(linked, SOURCE_A, "token") == f"synthetic-entered-{OWN}"
