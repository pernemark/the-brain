"""The ``BRAIN_LOCAL_ROOTS`` setting: default, accepted form and start-up refusals (M04-16 crit. 1).

Every rejected value holds a canary; the error text never repeats it. Synthetic paths only.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings

CANARY = "LEAK-CANARY-ROOT"
NUMBER = 918273645


@pytest.fixture(autouse=True)
def _no_ambient_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAIN_LOCAL_ROOTS", raising=False)


def _refused_env(monkeypatch: pytest.MonkeyPatch, value: Any) -> str:
    monkeypatch.setenv("BRAIN_LOCAL_ROOTS", json.dumps(value))
    with pytest.raises(ValidationError) as info:
        Settings()
    text = str(info.value)
    assert CANARY not in text
    assert str(NUMBER) not in text
    assert "local_roots" in text  # the setting is named
    return text


def test_unset_is_empty() -> None:
    assert Settings().local_roots == []


def test_a_list_of_canonical_paths_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    roots = ["/srv/share", "/data/files/team-a", "/srv/caf\u00e9"]
    monkeypatch.setenv("BRAIN_LOCAL_ROOTS", json.dumps(roots))
    assert Settings().local_roots == roots


def test_sixty_four_entries_are_accepted() -> None:
    roots = [f"/srv/r{n}" for n in range(64)]
    assert Settings.model_validate({"local_roots": roots}).local_roots == roots


@pytest.mark.parametrize(
    "entry",
    [
        f"srv/{CANARY}",  # relative
        f"./{CANARY}",
        "/",
        f"/srv/{CANARY}/",  # trailing /
        f"/srv/./{CANARY}",
        f"/srv/../{CANARY}",
        f"/srv/{CANARY}/..",
        f"/srv//{CANARY}",  # empty segment
        f"//{CANARY}",
        f"/srv/{CANARY}\x00x",  # NUL
        f"/srv/{CANARY}\ud800",  # not encodable
        "",
        NUMBER,  # not a str
        [f"/srv/{CANARY}"],
        {"path": f"/srv/{CANARY}"},
        None,
        True,
    ],
    ids=repr,
)
def test_an_invalid_entry_fails_start_up_without_the_value(
    monkeypatch: pytest.MonkeyPatch, entry: Any
) -> None:
    if isinstance(entry, str) and "\ud800" in entry:
        # A lone surrogate cannot pass through the environment; validate it directly.
        with pytest.raises(ValidationError) as info:
            Settings.model_validate({"local_roots": ["/srv/ok", entry]})
        assert CANARY not in str(info.value)
        assert "local_roots.1" in str(info.value)
        return
    text = _refused_env(monkeypatch, ["/srv/ok", entry])
    assert "local_roots.1" in text  # the entry's position


def test_a_path_over_the_byte_bound_is_refused() -> None:
    long = "/srv/" + CANARY + "a" * (4 * 4096)
    with pytest.raises(ValidationError) as info:
        Settings.model_validate({"local_roots": [long]})
    assert CANARY not in str(info.value)


def test_more_than_sixty_four_entries_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _refused_env(monkeypatch, [f"/srv/{CANARY}{n}" for n in range(65)])


@pytest.mark.parametrize("value", [f"/srv/{CANARY}", NUMBER, {"a": f"/{CANARY}"}], ids=repr)
def test_a_value_that_is_not_a_list_is_refused(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    _refused_env(monkeypatch, value)


def test_a_str_subclass_is_refused() -> None:
    class Sly(str):
        pass

    with pytest.raises(ValidationError):
        Settings.model_validate({"local_roots": [Sly("/srv/share")]})
