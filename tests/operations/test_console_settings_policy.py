"""Names, shown settings and the digest, pure (M13-5 criteria 6 and 7)."""

from __future__ import annotations

import copy
import random
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import sources
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import config_digest
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations.console_settings_policy import (
    NOT_USABLE,
    references,
    settings_digest,
    shown_settings,
)
from tests.console.contract_check import CONSOLE, _names

A = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
B = UUID("ffeeddcc-bbaa-4998-8776-655443322110")
OWN = source_secret_name(A, "token")
OTHER = source_secret_name(B, "token")


def test_own_names_are_shown_as_console_names_at_any_depth() -> None:
    config = {
        "token_ref": OWN,
        "nested": {"key_ref": source_secret_name(A, "key"), "url": "https://example.invalid"},
        "list": [{"token_ref": OWN}, [{"placed_ref": "a_file"}], 1, None, True, 1.5],
        "text": OWN,
        "note": "console:token",
        "other": f"see {OTHER}",
    }
    before = copy.deepcopy(config)
    assert shown_settings(config, A) == {
        "token_ref": "console:token",
        "nested": {"key_ref": "console:key", "url": "https://example.invalid"},
        "list": [{"token_ref": "console:token"}, [{"placed_ref": "a_file"}], 1, None, True, 1.5],
        "text": OWN,
        "note": "console:token",
        "other": f"see {OTHER}",
    }
    assert config == before


def test_turning_the_console_names_back_gives_the_stored_settings() -> None:
    def back(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {name: back(inner, name) for name, inner in value.items()}
        if isinstance(value, list):
            return [back(inner) for inner in value]
        if key.endswith("_ref") and str(value).startswith("console:"):
            return source_secret_name(A, value.removeprefix("console:"))
        return value

    config = {"token_ref": OWN, "in": [{"k_ref": source_secret_name(A, "k")}], "p_ref": "file"}
    assert back(shown_settings(config, A)) == config


@pytest.mark.parametrize(
    "name", [OTHER, "ui.", "ui.token", f"ui.{A.hex}", f"ui.{A.hex}.Bad", f"ui.{A}.token"]
)
def test_a_reserved_name_that_is_not_its_own_is_one_fixed_text(name: str) -> None:
    shown = shown_settings({"token_ref": name}, A)
    assert is_secret_name(name)  # the control: the writer accepts each of them
    assert shown == {"token_ref": NOT_USABLE}
    assert references([name], A, frozenset({"token"})) == [{"name": NOT_USABLE, "stored": None}]
    assert CONSOLE.fullmatch(NOT_USABLE) is None
    assert not is_secret_name(NOT_USABLE)


@pytest.mark.parametrize("value", ["pasted secret!", "", "a/b", "a..b", "x" * 129, 7, True, None])
def test_a_value_that_is_no_name_is_null(value: Any) -> None:
    assert shown_settings({"token_ref": value}, A) == {"token_ref": None}


def test_a_pasted_token_in_the_form_of_a_name_is_shown_as_one() -> None:
    """The documented limit: the writer accepts it too."""
    pasted = "SyntheticToken_0123456789"
    sources.check_config_key("token_ref", pasted)
    assert shown_settings({"token_ref": pasted}, A) == {"token_ref": pasted}


def test_an_object_or_list_under_a_ref_key_shows_only_its_names() -> None:
    config = {
        "auth_ref": {"value": "pasted", "n": 7, "more": ["pasted"], "token_ref": OWN},
        "list_ref": ["pasted", {"key_ref": "a_file", "url": "pasted"}],
    }
    shown = shown_settings(config, A)
    assert shown == {
        "auth_ref": {"value": None, "n": None, "more": [None], "token_ref": "console:token"},
        "list_ref": [None, {"key_ref": "a_file", "url": None}],
    }


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "Password",
        "authToken",
        "api_key",
        "client-secret",
        "Token_REF",
        "пароль",
        "",
        "a b",
    ],
)
def test_the_value_of_a_key_the_writer_refuses_is_null(key: str) -> None:
    with pytest.raises(InvalidInput):
        sources.check_config_key(key, "x")
    config = {key: "synthetic-value", "in": [{key: {"a": 1, "b_ref": "a_file"}}], "author": "kept"}
    assert shown_settings(config, A) == {
        key: None,
        "in": [{key: {"a": None, "b_ref": "a_file"}}],
        "author": "kept",
    }


KEYS = ("token_ref", "a_ref", "url", "password", "Token_REF", "ключ_ref", "list")
VALUES = (OWN, OTHER, "ui.x", "a_file", "database_password", "no name!", "console:x", "", 1, None)


def random_value(rng: random.Random, depth: int) -> Any:
    kind = rng.randrange(4) if depth else 0
    if kind == 2:
        return {k: random_value(rng, depth - 1) for k in rng.sample(KEYS, rng.randrange(4))}
    if kind == 3:
        return [random_value(rng, depth - 1) for _ in range(rng.randrange(3))]
    return rng.choice(VALUES)


def test_references_and_shown_settings_never_disagree() -> None:
    """Whatever a row holds, the names in the shown settings are the shown forms of the names the
    engine and the overview find, so `not_needed` and `references` cannot contradict the page."""
    rng = random.Random(135)
    seen = 0
    for _ in range(3000):
        config = {k: random_value(rng, 3) for k in rng.sample(KEYS, 4)}
        listed = [each["name"] for each in references(referenced_secrets(config), A, frozenset())]
        assert listed == sorted(_names(shown_settings(config, A))), config
        seen += bool(listed)
    assert seen > 1000  # the control


def test_references_are_distinct_sorted_and_say_what_is_stored() -> None:
    names = ["z_file", OWN, OTHER, "ui.bad", source_secret_name(A, "key")]
    assert references(names, A, frozenset({"key"})) == [
        {"name": NOT_USABLE, "stored": None},
        {"name": "console:key", "stored": True},
        {"name": "console:token", "stored": False},
        {"name": "z_file", "stored": None},
    ]


# --- criterion 7: the digest ----------------------------------------------------------------------


def test_the_digest_covers_the_type_the_settings_and_both_schedules() -> None:
    config = {"b": [1, {"y": None, "x": "é"}], "a_ref": OWN}
    base = settings_digest("web", config, "0 * * * *", None)
    assert len(base) == 64
    reordered = {"a_ref": OWN, "b": [1, {"x": "é", "y": None}]}
    assert settings_digest("web", reordered, "0 * * * *", None) == base
    others = [
        settings_digest("files", config, "0 * * * *", None),
        settings_digest("web", {**config, "c": 1}, "0 * * * *", None),
        settings_digest("web", {**config, "a_ref": OTHER}, "0 * * * *", None),
        settings_digest("web", config, "1 * * * *", None),
        settings_digest("web", config, None, None),
        settings_digest("web", config, None, "0 * * * *"),
        settings_digest("web", config, "0 * * * *", "0 * * * *"),
        settings_digest("web", shown_settings(config, A), "0 * * * *", None),
        config_digest("web", config),
    ]
    assert len({base, *others}) == len(others) + 1


def test_the_digest_is_never_the_binding_s() -> None:
    for config in ({}, {"a": 1}, {"config": {}, "connector_type": "web"}):
        for schedule in (None, "* * * * *"):
            assert settings_digest("web", config, schedule, None) != config_digest("web", config)


def test_a_number_that_is_not_json_is_refused() -> None:
    with pytest.raises(ValueError, match="JSON"):
        settings_digest("web", {"a": float("nan")}, None, None)
