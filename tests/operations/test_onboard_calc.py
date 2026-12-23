"""The pure rules of onboarding (M12-8 decisions 5, 7 and 8, criteria 3 and 5). Synthetic names."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES, Binding, config_digest
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations import onboard_calc
from brain.operations.onboard_calc import key_paths, plan, platform_refusal, references
from brain.operations.onboard_output_calc import text_lines

SOURCE = UUID(int=7)
CONFIGS: tuple[Any, ...] = (
    {},
    {"base_url": "https://wiki.test"},
    {"a_ref": "one"},
    {"a_ref": "one", "b_ref": "one"},
    {"a_ref": "one", "b_ref": "two"},
    {"auth": {"a_ref": "one"}},
    {"auth": {"deep": {"a_ref": "one"}}, "a_ref": "two"},
    {"sites": [{"a_ref": "one"}, {"a_ref": "two"}]},
    {"sites": [{"a_ref": "one"}, {"b": [{"a_ref": "one"}]}]},
    {"sites": [[{"a_ref": "one"}]]},
    {"a_REF": "one"},
    {"A_Ref": "one", "a_ref": "two"},
    {"a_ref": "no name"},
    {"a_ref": "../one"},
    {"a_ref": ""},
    {"a_ref": None},
    {"a_ref": 3},
    {"a_ref": {"b_ref": "one"}},
    {"a_ref": ["one", {"b_ref": "two"}]},
    {"ref": "one"},
    {"_ref": "one"},
    {"a_ref": "ui.x"},
    {"names": ["one", "two"]},
    MappingProxyType({"a": ({"a_ref": "one"},)}),
    [{"a_ref": "one"}],
    "one",
)


@pytest.mark.parametrize("config", CONFIGS, ids=repr)
def test_key_paths_names_are_those_the_engine_reads(config: object) -> None:
    assert frozenset(key_paths(config)) == referenced_secrets(config)


def test_key_paths_shows_every_place() -> None:
    config = {
        "auth": {"credential_ref": "one"},
        "sites": [{"key_ref": "one"}, {"deep": [{"key_ref": "two"}]}],
    }
    assert key_paths(config) == {
        "one": ("config.auth.credential_ref", "config.sites[0].key_ref"),
        "two": ("config.sites[1].deep[0].key_ref",),
    }


@pytest.mark.parametrize("name", sorted(PLATFORM_SECRET_NAMES))
def test_every_platform_name_is_refused(name: str) -> None:
    text = platform_refusal(name, "config.x_ref", None)
    assert text is not None
    assert text.startswith("`config.x_ref` names ")
    assert "platform secret" in text
    assert "BRAIN_EMBEDDINGS_CREDENTIAL_REF" not in text
    named = platform_refusal(name, "config.x_ref", name)
    assert named is not None
    assert "names the embeddings credential" in named


def test_a_platform_name_without_a_text_of_its_own_gets_the_generic_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(onboard_calc, "platform_secret_names", lambda _named: {"later_addition"})
    text = platform_refusal("later_addition", "config.x_ref", None)
    assert text == onboard_calc.PLATFORM_TEXT.format(where="config.x_ref")


def test_an_ordinary_name_is_not_refused() -> None:
    assert platform_refusal("wiki_token", "x", None) is None
    assert platform_refusal("wiki_token", "x", "embed_token") is None


def test_classes() -> None:
    own, other = source_secret_name(SOURCE, "token"), source_secret_name(uuid4(), "token")
    config = {"a_ref": "one", "b_ref": "embed_token", "c_ref": own, "d_ref": other}
    kinds = {each.name: each.kind for each in references(config, SOURCE, "embed_token")}
    assert kinds == {
        "one": "bindable",
        "embed_token": "platform",
        own: "bindable",
        other: "reserved",
    }
    # A source that does not exist yet has no entered credential of its own.
    assert {each.kind for each in references({"c_ref": own}, None, None)} == {"reserved"}


def state(config: dict[str, Any], names: set[str] | None, named: str | None = None) -> str:
    binding = None
    if names is not None:
        binding = Binding(SOURCE, frozenset(names), config_digest("web", config))
    return plan(SOURCE, "web", config, binding, named).state


def test_the_state_of_a_binding() -> None:
    config = {"a_ref": "one", "b_ref": "two"}
    assert state({}, None) == "current"
    assert state(config, None) == "none"
    assert state(config, {"one"}) == "partial"
    assert state(config, {"one", "two"}) == "current"
    assert state(config, {"one", "two"}, "two") == "partial"
    outdated = Binding(SOURCE, frozenset({"one", "two"}), "0" * 64)
    assert plan(SOURCE, "web", config, outdated, None).state == "outdated"
    # A row that binds a platform name or another source's credential covers neither.
    assert state({"a_ref": "database_password"}, {"database_password"}) == "partial"
    other = source_secret_name(uuid4(), "token")
    assert state({"a_ref": other}, {other}) == "partial"


def test_the_lock_key_is_a_signed_64_bit_number_of_the_name() -> None:
    keys = {onboard_calc.add_lock_key(f"source-{number}") for number in range(100)}
    assert len(keys) == 100
    assert all(-(2**63) <= key < 2**63 for key in keys)
    assert onboard_calc.add_lock_key("a") == onboard_calc.add_lock_key("a")


def test_no_repr_shows_a_name() -> None:
    found = plan(SOURCE, "web", {"a_ref": "canary"}, Binding(SOURCE, frozenset({"canary"}), ""), "")
    assert "canary" not in repr(found) + repr(found.references)


def test_lines_escape_what_they_print() -> None:
    fields = {
        "name": "a\nenabled: true",
        "on": True,
        "none": None,
        "list": [],
        "counts": {"a": 1, "b": 2},
        "references": [{"name": "x", "paths": ["config.\x1b", "config.b"]}, {"name": "y"}],
    }
    assert text_lines(fields) == [
        "name: a\\x0aenabled: true",
        "on: true",
        "none: -",
        "list: -",
        "counts: a=1 b=2",
        "references: name=x paths=config.\\x1b,config.b",
        "references: name=y",
    ]


@pytest.mark.parametrize(
    "address",
    [
        "https://user@a.invalid",
        "https://user:pw@a.invalid/x",
        "HTTPS://:pw@a.invalid",
        " \thttps://u@a.invalid",
        "git+ssh://git@a.invalid/x.git",
        "https://a@b@c.invalid",
        "smb://domain;user:p%40w@a.invalid/share",
    ],
)
def test_an_address_with_a_credential_is_found_at_its_place(address: str) -> None:
    """M13-6 decision 12."""
    assert onboard_calc.credential_address({"url": address}) == "config.url"
    nested = {"a": "x", "in": [{"b": 1}, {"list": ["x", address]}]}
    assert onboard_calc.credential_address(nested) == "config.in[1].list[1]"


@pytest.mark.parametrize(
    "text",
    [
        "https://a.invalid/@user",
        "https://a.invalid?x=a@b",
        "https://a.invalid#a@b",
        "a@b.invalid",
        "git@a.invalid:x/y.git",
        "see https://user@a.invalid",
        "//user@a.invalid",
        "",
    ],
)
def test_any_other_text_is_no_address_with_a_credential(text: str) -> None:
    assert onboard_calc.credential_address({"url": text, "n": [1, None, True]}) is None
