"""The definition file (M12-8 decision 3, criterion 1). Synthetic data only."""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any

import pytest

from brain.operations.onboard_definition import MAX_FILE_BYTES, Definition, check_shape, parse, read
from brain.operations.onboard_source import INVALID, Refused

HEAD = b'name = "wiki"\nconnector_type = "web"\n'
CANARY = "canary-value"
BAD: dict[str, bytes] = {
    "too large": HEAD + b"[config]\n#" + b"x" * MAX_FILE_BYTES,
    "not UTF-8": HEAD + b'config = {a = "\xff"}',
    "not TOML": HEAD + b"config = {",
    "a byte order mark": b"\xef\xbb\xbf" + HEAD + b"[config]",
    "empty": b"",
    "unknown key": HEAD + b"extra = 1\n[config]",
    "enabled": HEAD + b"enabled = true\n[config]",
    "no name": b'connector_type = "web"\n[config]',
    "no type": b'name = "wiki"\n[config]',
    "no config": HEAD,
    "name is no text": b'name = 3\nconnector_type = "web"\n[config]',
    "name with NUL": b'name = "a\\u0000"\nconnector_type = "web"\n[config]',
    "type is no text": b'name = "wiki"\nconnector_type = []\n[config]',
    "schedule is no text": HEAD + b"schedule = 5\n[config]",
    "reconcile schedule is no text": HEAD + b"reconcile_schedule = [1]\n[config]",
    "config is no table": HEAD + b"config = [1]",
    "date": HEAD + b"config = {a = 2026-01-01}",
    "time": HEAD + b"config = {a = 10:00:00}",
    "datetime in an array of tables": HEAD + b"[[config.a]]\nb = [2026-01-01T10:00:00Z]",
    "nan": HEAD + b"config = {a = [nan]}",
    "inf": HEAD + b"config = {a = {b = -inf}}",
    "a float past the range": HEAD + b"config = {a = 1e999}",
    "an integer past the range": HEAD + b"config = {a = 0x" + b"f" * 5000 + b"}",
    "text with NUL": HEAD + b'config = {a = "x\\u0000"}',
    "key with NUL": HEAD + b'config = {"a\\u0000" = 1}',
    "deep dotted key": HEAD + b"config." + b"a." * 20_000 + b"a = 1",
    "deep array": HEAD + b"config = {a = " + b"[" * 20_000 + b"]" * 20_000 + b"}",
}


@pytest.mark.parametrize("data", BAD.values(), ids=BAD)
def test_a_bad_file_is_refused(data: bytes) -> None:
    with pytest.raises(Refused) as info:
        parse(data)
    assert info.value.code == INVALID
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_a_refusal_repeats_no_value() -> None:
    for data in (
        HEAD + f'config = {{a = "{CANARY}'.encode(),
        HEAD + f'{CANARY} = 1\nconfig = {{a = "x"}}'.encode(),
        HEAD + f'config = {{a = "{CANARY}\\u0000"}}'.encode(),
    ):
        with pytest.raises(Refused) as info:
            parse(data)
        assert CANARY not in "".join(traceback.format_exception(info.value))


def test_the_path_of_a_bad_value_is_shown() -> None:
    with pytest.raises(Refused, match=r"`config\.sites\[1\]\.when` must be") as info:
        parse(HEAD + b"[[config.sites]]\n[[config.sites]]\nwhen = 2026-01-01")
    assert info.value.field == "config"


def test_a_good_file() -> None:
    data = HEAD + (
        b'schedule = "0 * * * *"\n[config]\nurl = "https://wiki.test/\xc3\xa9"\ndepth = 3\n'
        b'rate = 0.5\nflag = true\n[config.auth]\ncredential_ref = "wiki_token"\n'
        b'[[config.spaces]]\nkey = "A"\n[[config.spaces]]\nkey = "B"\ntags = ["x", "y"]\n'
    )
    assert parse(data) == Definition(
        "wiki",
        "web",
        {
            "url": "https://wiki.test/\u00e9",
            "depth": 3,
            "rate": 0.5,
            "flag": True,
            "auth": {"credential_ref": "wiki_token"},
            "spaces": [{"key": "A"}, {"key": "B", "tags": ["x", "y"]}],
        },
        "0 * * * *",
        None,
    )


def test_a_file_of_exactly_the_limit_is_read(tmp_path: Path) -> None:
    head = HEAD + b"[config]\n#"
    path = tmp_path / "d.toml"
    path.write_bytes(head + b"x" * (MAX_FILE_BYTES - len(head)))
    assert read(path).name == "wiki"


def test_a_file_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    for path in (tmp_path / "missing", tmp_path, Path("a\x00b")):
        with pytest.raises(Refused, match="cannot be read"):
            read(path)


@pytest.mark.parametrize("value", [{1: "a"}, {"a": b"x"}, {"a": (1,)}, {"a": "\ud800"}])
def test_a_definition_that_is_no_file_is_checked_too(value: Any) -> None:
    """The console builds a :class:`Definition` from its own request."""
    with pytest.raises(Refused):
        check_shape(Definition("wiki", "web", value))
    assert "wiki" not in repr(Definition("wiki", "web", {}))
