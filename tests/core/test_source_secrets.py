"""The writer ``brain.core.source_secrets`` (M13-2 criteria 5 to 9; decisions 6 to 10) on the real
filesystem. Synthetic values only."""

from __future__ import annotations

import logging
import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.config import Settings
from brain.core.catalog.errors import InvalidInput
from brain.core.secret_refs import MAX_SECRET_BYTES, Secret
from brain.core.source_secret_names_policy import source_secret_name, temporary_name
from brain.core.source_secrets import (
    SourceSecretsUnavailable,
    delete_all,
    drop,
    held,
    put_in_place,
    store,
    stored_fields,
)
from tests.core.source_secret_support import (
    SOURCE_A,
    SOURCE_B,
    entered,
    temporaries,
    time_of,
    two_directories,
    value_of,
)

OLD = "synthetic-old-value"
NEW = "synthetic-new-value-longer"


def said_by_the_writer(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """The records of the module under test: ``caplog`` holds those of every logger, and another's
    can arrive at any time in a process that ran other tests before."""
    return [r for r in caplog.records if r.name == "brain.core.source_secrets"]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return two_directories(tmp_path)


# --- criterion 5: store -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "x",
        "x" * MAX_SECRET_BYTES,
        "é" * (MAX_SECRET_BYTES // 2),
        "synthetic-pässwörd-密钥",
        "-----BEGIN SYNTHETIC KEY-----\nAAAA\nBBBB\n-----END SYNTHETIC KEY-----",
        "  spaces are kept  ",
    ],
    ids=["1 byte", "65536 bytes", "65536 bytes of 2", "multi-byte", "multi-line", "spaces"],
)
def test_a_stored_value_is_read_back(settings: Settings, value: str) -> None:
    store(settings, SOURCE_A, "token", Secret(value))
    assert value_of(settings, SOURCE_A, "token") == value
    assert temporaries(settings) == []


def test_one_trailing_newline_is_not_part_of_the_value_read(settings: Settings) -> None:
    store(settings, SOURCE_A, "token", Secret("line\n\n"))
    assert value_of(settings, SOURCE_A, "token") == "line\n"


@pytest.mark.parametrize(
    "value",
    [
        "x" * (MAX_SECRET_BYTES + 1),
        "é" * (MAX_SECRET_BYTES // 2) + "x",
        "",
        " \t\n",
        "a\0b",
        "a\ud800b",
    ],
    ids=["65537 bytes", "65537 bytes of 2", "empty", "whitespace", "NUL", "surrogate"],
)
def test_a_refused_value_keeps_the_old_one(settings: Settings, value: str) -> None:
    store(settings, SOURCE_A, "token", Secret(OLD))
    with pytest.raises(InvalidInput):
        store(settings, SOURCE_A, "token", Secret(value))
    assert value_of(settings, SOURCE_A, "token") == OLD
    assert temporaries(settings) == []


@pytest.mark.parametrize(
    ("source_id", "field", "value"),
    [
        (str(SOURCE_A), "token", Secret("x")),
        (SOURCE_A, "../token", Secret("x")),
        (SOURCE_A, "Token", Secret("x")),
        (SOURCE_A, "token", "synthetic-plain-text"),
        (SOURCE_A, "token", Secret(b"x")),  # type: ignore[arg-type]
    ],
)
def test_a_wrong_argument_is_refused(
    settings: Settings, source_id: Any, field: str, value: Any
) -> None:
    with pytest.raises(InvalidInput):
        store(settings, source_id, field, value)
    assert settings.source_secrets_dir is not None
    assert os.listdir(settings.source_secrets_dir) == []


@pytest.mark.parametrize("umask", [0o000, 0o077])
def test_the_mode_is_0640_whatever_the_umask(settings: Settings, umask: int) -> None:
    previous = os.umask(umask)
    try:
        store(settings, SOURCE_A, "token", Secret(OLD))
        store(settings, SOURCE_A, "token", Secret(NEW))
    finally:
        os.umask(previous)
    status = entered(settings, SOURCE_A, "token").stat()
    assert stat.S_IMODE(status.st_mode) == 0o640


def test_a_source_holds_64_fields_and_replacing_one_works(settings: Settings) -> None:
    for number in range(64):
        store(settings, SOURCE_A, f"f{number}", Secret(OLD))
    with pytest.raises(InvalidInput):
        store(settings, SOURCE_A, "f64", Secret(NEW))
    assert len(stored_fields(settings, SOURCE_A)) == 64
    store(settings, SOURCE_A, "f63", Secret(NEW))
    assert value_of(settings, SOURCE_A, "f63") == NEW
    store(settings, SOURCE_B, "f64", Secret(NEW))  # the limit is per source


def test_stored_fields_lists_only_the_source_s_own_regular_files(settings: Settings) -> None:
    assert stored_fields(settings, SOURCE_A) == frozenset()
    store(settings, SOURCE_A, "token", Secret(OLD))
    store(settings, SOURCE_A, "key", Secret(OLD))
    store(settings, SOURCE_B, "other", Secret(OLD))
    entered(settings, SOURCE_A, "folder").mkdir()
    os.mkfifo(entered(settings, SOURCE_A, "pipe"))
    assert stored_fields(settings, SOURCE_A) == {"token", "key"}
    assert stored_fields(settings, SOURCE_B) == {"other"}


# --- M13-5 criterion 9: several sources from one listing ----------------------------------------


def leftover(settings: Settings, source_id: UUID) -> Path:
    assert settings.source_secrets_dir is not None
    return settings.source_secrets_dir / temporary_name(source_id, "0" * 32)


def test_held_tells_the_fields_and_whether_anything_is_left(settings: Settings) -> None:
    directory = settings.source_secrets_dir
    assert directory is not None
    kinds = {name: uuid4() for name in ("file", "temporary", "symlink", "directory", "fifo")}
    nothing = uuid4()
    store(settings, kinds["file"], "token", Secret(OLD))
    leftover(settings, kinds["temporary"]).write_text("left by a crash")
    entered(settings, kinds["symlink"], "token").symlink_to(directory / "absent")
    entered(settings, kinds["directory"], "token").mkdir()
    os.mkfifo(entered(settings, kinds["fifo"], "token"))
    mixed = SOURCE_A
    store(settings, mixed, "token", Secret(OLD))
    store(settings, mixed, "key", Secret(OLD))
    entered(settings, mixed, "folder").mkdir()
    leftover(settings, mixed).write_text("left by a crash")
    unrelated = (
        "unrelated",
        "ui.",
        f"ui.{nothing}.token",  # with dashes
        f"ui.{nothing.hex}",
        f"ui.{nothing.hex}.No",
        f"ui.{nothing.hex.upper()}.token",
        f".ui.{nothing.hex}.token",
        f"xx.{nothing.hex}.token",
        f".ui.{nothing.hex}.{'0' * 31}.tmp",
    )
    for name in unrelated:
        (directory / name).write_text("x")
    ids = [*kinds.values(), mixed, nothing]
    found = held(settings, ids)
    assert list(found) == ids
    assert found[mixed].fields == {"token", "key"}
    assert found[mixed].left is True
    assert found[kinds["file"]].fields == {"token"}
    for name, source_id in kinds.items():
        assert found[source_id].left is True, name
        if name != "file":
            assert found[source_id].fields == frozenset(), name
    assert (found[nothing].fields, found[nothing].left) == (frozenset(), False)
    assert "token" not in repr(found) + str(found[mixed])
    for source_id in ids:  # `left` is false exactly when `delete_all` has nothing to remove
        try:
            tried = delete_all(settings, source_id) > 0
        except SourceSecretsUnavailable:
            tried = True
        assert tried is found[source_id].left


def test_held_lists_the_directory_once_for_many_sources(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [uuid4() for _ in range(200)]
    for source_id in ids:
        store(settings, source_id, "token", Secret(OLD))
    listings: list[Any] = []
    real = os.listdir

    def counted(path: Any) -> list[Any]:
        listings.append(path)
        return real(path)

    monkeypatch.setattr(os, "listdir", counted)
    found = held(settings, ids)
    assert len(listings) == 1
    assert all(each.fields == {"token"} and each.left for each in found.values())
    assert len(found) == 200


def test_a_file_removed_since_the_listing_is_not_held(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = source_secret_name(SOURCE_A, "token")
    monkeypatch.setattr(os, "listdir", lambda _: [name])
    found = held(settings, [SOURCE_A])[SOURCE_A]
    assert (found.fields, found.left) == (frozenset(), False)


def test_held_refuses_an_id_that_is_no_uuid(settings: Settings) -> None:
    with pytest.raises(InvalidInput):
        held(settings, [SOURCE_A, str(SOURCE_B)])  # type: ignore[list-item]


# --- criterion 6: atomicity ---------------------------------------------------------------------


def fail_create(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.open

    def broken(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if flags & os.O_CREAT:
            raise OSError("injected")
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", broken)


def fail_write_halfway(monkeypatch: pytest.MonkeyPatch) -> None:
    real, calls = os.write, []

    def broken(descriptor: int, data: Any) -> int:
        calls.append(1)
        if len(calls) > 1:
            raise OSError("injected")
        return real(descriptor, bytes(data)[:3])

    monkeypatch.setattr(os, "write", broken)


def fail(name: str) -> Callable[[pytest.MonkeyPatch], None]:
    def patch(monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*_: Any, **__: Any) -> None:
            raise OSError("injected")

        monkeypatch.setattr(os, name, broken)

    return patch


STEPS = {
    "create": fail_create,
    "mode": fail("fchmod"),
    "write": fail_write_halfway,
    "fsync": fail("fsync"),
    "rename": fail("rename"),
}


@pytest.mark.parametrize("step", STEPS.values(), ids=STEPS.keys())
@pytest.mark.parametrize("held", [True, False])
def test_a_failure_at_any_step_keeps_the_old_value_and_no_temporary_file(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    step: Callable[[pytest.MonkeyPatch], None],
    held: bool,
) -> None:
    if held:
        store(settings, SOURCE_A, "token", Secret(OLD))
    step(monkeypatch)
    with pytest.raises(SourceSecretsUnavailable):
        store(settings, SOURCE_A, "token", Secret(NEW))
    monkeypatch.undo()
    assert temporaries(settings) == []
    assert stored_fields(settings, SOURCE_A) == ({"token"} if held else set())
    if held:
        assert value_of(settings, SOURCE_A, "token") == OLD


def test_a_failing_flush_of_the_directory_raises_with_the_new_value_in_place(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one exception the docstring states: after the rename there is no way back."""
    store(settings, SOURCE_A, "token", Secret(OLD))
    real = os.fsync

    def broken(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("injected")
        real(descriptor)

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(SourceSecretsUnavailable):
        store(settings, SOURCE_A, "token", Secret(NEW))
    monkeypatch.undo()
    assert value_of(settings, SOURCE_A, "token") == NEW
    assert temporaries(settings) == []


def test_a_short_write_is_continued(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: real(fd, bytes(data)[:5]))
    store(settings, SOURCE_A, "token", Secret(NEW))
    assert value_of(settings, SOURCE_A, "token") == NEW


def test_the_file_is_flushed_before_the_rename_and_the_directory_after(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[str] = []
    real_fsync, real_rename = os.fsync, os.rename

    def fsync(descriptor: int) -> None:
        is_directory = stat.S_ISDIR(os.fstat(descriptor).st_mode)
        steps.append("directory" if is_directory else "file")
        real_fsync(descriptor)

    def rename(*args: Any, **kwargs: Any) -> None:
        steps.append("rename")
        real_rename(*args, **kwargs)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "rename", rename)
    store(settings, SOURCE_A, "token", Secret(NEW))
    assert steps == ["file", "rename", "directory"]


def test_readers_beside_a_writer_see_only_whole_values(settings: Settings) -> None:
    values = ("a" * 50_000, "b" * 9)
    store(settings, SOURCE_A, "token", Secret(values[0]))
    done = threading.Event()
    seen: set[str] = set()
    errors: list[Exception] = []

    def read() -> None:
        while not done.is_set():
            try:
                seen.add(value_of(settings, SOURCE_A, "token"))
            except Exception as error:
                errors.append(error)

    readers = [threading.Thread(target=read) for _ in range(3)]
    for thread in readers:
        thread.start()
    try:
        for number in range(200):
            store(settings, SOURCE_A, "token", Secret(values[number % 2]))
    finally:
        done.set()
        for thread in readers:
            thread.join()
    assert errors == []
    assert seen <= set(values)
    assert seen


# --- M12-62: the two steps ----------------------------------------------------------------------


def test_the_first_step_writes_and_syncs_and_puts_nothing_in_place(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store(settings, SOURCE_A, "token", Secret(OLD))
    synced: list[int] = []
    real = os.fsync

    def fsync(descriptor: int) -> None:
        synced.append(descriptor)
        real(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)
    with caplog.at_level(logging.DEBUG):
        written = store(settings, SOURCE_A, "token", Secret(NEW), False)
        assert said_by_the_writer(caplog) == []  # nothing is stored yet
        assert len(synced) == 1
        assert temporaries(settings) == [written.temporary]
        assert repr(written) == "<Written>"
        assert value_of(settings, SOURCE_A, "token") == OLD
        assert put_in_place(settings, written) == time_of(settings, SOURCE_A, "token")
    assert [r.getMessage() for r in said_by_the_writer(caplog)] == ["source credential stored"]
    assert value_of(settings, SOURCE_A, "token") == NEW
    assert temporaries(settings) == []


def test_the_second_step_asks_directly_before_the_rename(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store(settings, SOURCE_A, "token", Secret(OLD))
    written = store(settings, SOURCE_A, "token", Secret(NEW), False)
    calls: list[str] = []
    real_open, real_rename = os.open, os.rename

    def opened(*args: Any, **kwargs: Any) -> int:
        calls.append("open")
        return real_open(*args, **kwargs)

    def renamed(*args: Any, **kwargs: Any) -> None:
        calls.append("rename")
        real_rename(*args, **kwargs)

    def still(answer: bool) -> Callable[[], bool]:
        def asked() -> bool:
            calls.append("asked")
            return answer

        return asked

    monkeypatch.setattr(os, "open", opened)
    monkeypatch.setattr(os, "rename", renamed)
    with caplog.at_level(logging.DEBUG):
        assert put_in_place(settings, written, still(False)) is None
    assert calls[-1] == "asked"
    assert said_by_the_writer(caplog) == []
    assert temporaries(settings) == [written.temporary]
    assert value_of(settings, SOURCE_A, "token") == OLD
    assert put_in_place(settings, written, still(True)) is not None
    assert calls[calls.index("rename") - 1] == "asked"
    assert value_of(settings, SOURCE_A, "token") == NEW


def put(settings: Settings, value: str) -> int:
    time = put_in_place(settings, store(settings, SOURCE_A, "token", Secret(value), False))
    assert time is not None
    assert time == held(settings, [SOURCE_A])[SOURCE_A].times["token"]
    return time


def test_a_new_value_has_a_later_time_with_a_clock_that_was_put_back(settings: Settings) -> None:
    """``docs/work/M13-41.md`` decision 2. Mutation: the time is not moved on."""
    first = put(settings, OLD)
    ahead = first + 3600 * 10**9  # so the clock of the next store is behind it
    os.utime(entered(settings, SOURCE_A, "token"), ns=(ahead, ahead))
    times = [ahead, put(settings, NEW), put(settings, NEW)]
    assert times == sorted(set(times))
    assert value_of(settings, SOURCE_A, "token") == NEW
    # The control: a time that is later by itself stays the one that the file system gave.
    os.utime(entered(settings, SOURCE_A, "token"), ns=(first, first))
    assert put(settings, OLD) < ahead


class FullSeconds:
    """A volume that keeps full seconds, and whose clock stands still."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, keeps: bool = True) -> None:
        self._utime, self._write = os.utime, os.fsync
        self.now, self.keeps = 1_700_000_000, keeps
        monkeypatch.setattr(os, "utime", self.utime)
        monkeypatch.setattr(os, "fsync", self.fsync)
        self._set: set[int] = set()

    def utime(self, path: int, *, ns: tuple[int, int]) -> None:
        self._set.add(os.fstat(path).st_ino)
        second = ns[1] // 10**9 if self.keeps else self.now
        self._utime(path, ns=(second * 10**9, second * 10**9))

    def fsync(self, descriptor: int) -> None:
        self._write(descriptor)
        status = os.fstat(descriptor)
        if stat.S_ISREG(status.st_mode) and status.st_ino not in self._set:
            self._utime(descriptor, ns=(self.now * 10**9, self.now * 10**9))


def test_two_values_in_one_second_of_a_coarse_volume_have_two_times(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = FullSeconds(monkeypatch)
    times = [put(settings, value) for value in (OLD, NEW, NEW)]
    assert times[0] == volume.now * 10**9
    assert times == sorted(set(times))
    assert all(time % 10**9 == 0 for time in times)


def test_a_volume_that_keeps_no_later_time_takes_no_second_value(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    FullSeconds(monkeypatch, keeps=False)
    put(settings, OLD)
    written = store(settings, SOURCE_A, "token", Secret(NEW), False)
    with pytest.raises(SourceSecretsUnavailable):
        put_in_place(settings, written)
    drop(settings, written)
    assert value_of(settings, SOURCE_A, "token") == OLD
    assert temporaries(settings) == []


def test_only_a_regular_file_has_a_time(settings: Settings) -> None:
    put(settings, OLD)
    base = entered(settings, SOURCE_A, "token").parent
    (base / source_secret_name(SOURCE_A, "link")).symlink_to(source_secret_name(SOURCE_A, "token"))
    (base / source_secret_name(SOURCE_A, "place")).mkdir()
    store(settings, SOURCE_A, "under_way", Secret(NEW), False)
    found = held(settings, [SOURCE_A, SOURCE_B])
    assert set(found[SOURCE_A].times) == {"token"} == found[SOURCE_A].fields
    assert (found[SOURCE_B].times, found[SOURCE_B].left) == ({}, False)


def test_a_dropped_step_leaves_the_old_value_and_no_temporary_file(settings: Settings) -> None:
    store(settings, SOURCE_A, "token", Secret(OLD))
    written = store(settings, SOURCE_A, "token", Secret(NEW), False)
    other = store(settings, SOURCE_A, "token", Secret(NEW), False)
    drop(settings, written)
    assert temporaries(settings) == [other.temporary]  # its own only
    drop(settings, written)  # there is none any more: no error
    drop(settings, other)
    assert temporaries(settings) == []
    assert value_of(settings, SOURCE_A, "token") == OLD
    with pytest.raises(SourceSecretsUnavailable):
        put_in_place(settings, written)


def test_a_removal_between_the_steps_takes_the_temporary_file(settings: Settings) -> None:
    written = store(settings, SOURCE_A, "token", Secret(NEW), False)
    assert delete_all(settings, SOURCE_A) == 1
    with pytest.raises(SourceSecretsUnavailable):
        put_in_place(settings, written)
    drop(settings, written)
    assert settings.source_secrets_dir is not None
    assert os.listdir(settings.source_secrets_dir) == []


def test_a_temporary_file_that_cannot_be_removed_is_an_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    written = store(settings, SOURCE_A, "token", Secret(NEW), False)
    fail("unlink")(monkeypatch)
    with pytest.raises(SourceSecretsUnavailable):
        drop(settings, written)


# --- criterion 7: symlinks at the target name ---------------------------------------------------


@pytest.mark.parametrize("case", ["outside", "another source", "missing"])
def test_store_replaces_a_symlink_and_never_writes_through_it(
    settings: Settings, tmp_path: Path, case: str
) -> None:
    outside = tmp_path / "outside"
    outside.write_text("synthetic-outside")
    store(settings, SOURCE_B, "token", Secret("synthetic-b"))
    target = entered(settings, SOURCE_A, "token")
    target.symlink_to(
        {
            "outside": outside,
            "another source": entered(settings, SOURCE_B, "token"),
            "missing": tmp_path / "absent",
        }[case]
    )
    assert stored_fields(settings, SOURCE_A) == frozenset()
    store(settings, SOURCE_A, "token", Secret(NEW))
    assert not target.is_symlink()
    assert value_of(settings, SOURCE_A, "token") == NEW
    assert stored_fields(settings, SOURCE_A) == {"token"}
    assert outside.read_text() == "synthetic-outside"
    assert value_of(settings, SOURCE_B, "token") == "synthetic-b"
    assert not (tmp_path / "absent").exists()


# --- criterion 8: delete ------------------------------------------------------------------------


def test_delete_all_removes_only_the_source_s_files(settings: Settings, tmp_path: Path) -> None:
    directory = settings.source_secrets_dir
    assert directory is not None
    outside = tmp_path / "outside"
    outside.write_text("synthetic-outside")
    for source_id in (SOURCE_A, SOURCE_B):
        store(settings, source_id, "token", Secret(OLD))
        store(settings, source_id, "key", Secret(OLD))
        (directory / temporary_name(source_id, "0" * 32)).write_text("left by a crash")
    entered(settings, SOURCE_A, "link").symlink_to(outside)
    unrelated = {"unrelated", f"ui.{SOURCE_A.hex}", f"ui.{SOURCE_A.hex}.No", ".hidden.tmp"}
    for name in unrelated:
        (directory / name).write_text("x")
    kept = {
        *unrelated,
        source_secret_name(SOURCE_B, "token"),
        source_secret_name(SOURCE_B, "key"),
        temporary_name(SOURCE_B, "0" * 32),
    }
    assert delete_all(settings, SOURCE_A) == 4
    assert set(os.listdir(directory)) == kept
    assert outside.read_text() == "synthetic-outside"
    assert delete_all(settings, SOURCE_A) == 0
    assert set(os.listdir(directory)) == kept


def test_delete_all_tries_every_file_and_a_second_call_finishes(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whichever of the files fails, first or last in the listing, the others go. One is a
    temporary file, which holds a value too."""
    names = [source_secret_name(SOURCE_A, f"f{number}") for number in range(4)]
    names.append(temporary_name(SOURCE_A, "0" * 32))
    for stuck in names:
        for number in range(4):
            store(settings, SOURCE_A, f"f{number}", Secret(OLD))
        leftover(settings, SOURCE_A).write_text("left by a crash")
        real = os.unlink

        def broken(
            path: str, *, dir_fd: int | None = None, stuck: str = stuck, real: Any = real
        ) -> None:
            if path == stuck:
                raise PermissionError("injected")
            real(path, dir_fd=dir_fd)

        monkeypatch.setattr(os, "unlink", broken)
        with pytest.raises(SourceSecretsUnavailable):
            delete_all(settings, SOURCE_A)
        monkeypatch.undo()
        assert settings.source_secrets_dir is not None
        assert os.listdir(settings.source_secrets_dir) == [stuck]
        assert delete_all(settings, SOURCE_A) == 1


def test_a_removal_is_logged_although_the_last_flush_fails(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store(settings, SOURCE_A, "token", Secret(OLD))
    fail("fsync")(monkeypatch)
    with caplog.at_level(logging.DEBUG), pytest.raises(SourceSecretsUnavailable):
        delete_all(settings, SOURCE_A)
    (record,) = said_by_the_writer(caplog)
    assert record.getMessage() == "source credentials removed"
    counts = {"source_id": str(SOURCE_A), "removed": 1, "left": 0}
    assert record.__dict__["fields"] == counts


def test_a_deleted_credential_is_no_longer_read(settings: Settings) -> None:
    from brain.core.connector_api import SecretUnavailable

    store(settings, SOURCE_A, "token", Secret(OLD))
    delete_all(settings, SOURCE_A)
    assert stored_fields(settings, SOURCE_A) == frozenset()
    with pytest.raises(SecretUnavailable):
        value_of(settings, SOURCE_A, "token")


# --- criterion 9: the directory at use ----------------------------------------------------------


@pytest.mark.parametrize("case", ["unset", "missing", "file", "loop", "overlap"])
def test_without_a_usable_directory_every_function_raises(
    settings: Settings, tmp_path: Path, case: str
) -> None:
    (tmp_path / "plain").write_text("x")
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "overlap").symlink_to("secrets")
    directory = None if case == "unset" else tmp_path / case.replace("file", "plain")
    changed = settings.model_copy(update={"source_secrets_dir": directory})
    calls: list[Callable[[], object]] = [
        lambda: store(changed, SOURCE_A, "token", Secret(OLD)),
        lambda: stored_fields(changed, SOURCE_A),
        lambda: held(changed, [SOURCE_A, SOURCE_B]),
        lambda: held(changed, []),
        lambda: delete_all(changed, SOURCE_A),
    ]
    for call in calls:
        with pytest.raises(SourceSecretsUnavailable):
            call()
    assert not (tmp_path / "missing").exists()
    assert os.listdir(tmp_path / "secrets") == []


def test_no_descriptor_is_left_open(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def descriptors() -> int:
        return len(os.listdir("/proc/self/fd"))

    if not Path("/proc/self/fd").exists():
        pytest.skip("no /proc")
    before = descriptors()
    store(settings, SOURCE_A, "token", Secret(OLD))
    value_of(settings, SOURCE_A, "token")
    stored_fields(settings, SOURCE_A)
    fail("rename")(monkeypatch)
    with pytest.raises(SourceSecretsUnavailable):
        store(settings, SOURCE_A, "token", Secret(NEW))
    delete_all(settings, SOURCE_A)
    assert descriptors() == before


def test_each_store_and_each_delete_is_logged_once_with_a_count(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """Decision 11: the source id and a count, nothing else."""
    with caplog.at_level(logging.DEBUG):
        store(settings, SOURCE_A, "token", Secret(OLD))
        store(settings, SOURCE_A, "key", Secret(OLD))
        stored_fields(settings, SOURCE_A)
        held(settings, [SOURCE_A])
        delete_all(settings, SOURCE_A)
    said = [
        (record.getMessage(), getattr(record, "fields", None))
        for record in said_by_the_writer(caplog)
    ]
    source = {"source_id": str(SOURCE_A)}
    assert said == [
        ("source credential stored", {**source, "stored": 1}),
        ("source credential stored", {**source, "stored": 2}),
        ("source credentials removed", {**source, "removed": 2, "left": 0}),
    ]
