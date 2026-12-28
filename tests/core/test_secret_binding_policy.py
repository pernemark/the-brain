"""``brain.core.secret_binding_policy`` (M12-7 criterion 2): the configuration digest and the
effective secret names. Pure; synthetic names only."""

from __future__ import annotations

import math
import re
from typing import Any
from uuid import uuid4

import pytest

from brain.core.secret_binding_policy import (
    PLATFORM_SECRET_NAMES,
    Binding,
    binding_state,
    config_digest,
    effective_names,
    platform_secret_names,
)
from brain.core.source_secret_names_policy import source_secret_name

CONFIG: dict[str, Any] = {
    "base_url": "https://source.invalid/api",
    "credential_ref": "a_token",
    "nested": {"list": [1, {"k": "v"}], "flag": True},
}


def digest(config: dict[str, Any], connector_type: str = "fake") -> str:
    return config_digest(connector_type, config)


def test_the_digest_is_lower_case_hex_sha256_of_the_specified_canonical_json() -> None:
    import hashlib
    import json

    expected = hashlib.sha256(
        json.dumps(
            {"connector_type": "fake", "config": CONFIG},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    assert digest(CONFIG) == expected
    assert re.fullmatch(r"[0-9a-f]{64}", expected)


def test_key_order_and_nesting_order_do_not_change_the_digest() -> None:
    """Mutation 13: without ``sort_keys`` the reordered configuration digests differently."""
    reordered = {
        "nested": {"flag": True, "list": [1, {"k": "v"}]},
        "credential_ref": "a_token",
        "base_url": "https://source.invalid/api",
    }
    assert list(reordered) != list(CONFIG)
    assert digest(reordered) == digest(CONFIG)


@pytest.mark.parametrize(
    "changed",
    [
        {**CONFIG, "base_url": "https://elsewhere.invalid/api"},  # one changed value
        {**CONFIG, "extra": "x"},  # one added key
        {**CONFIG, "nested": {"list": [1.0, {"k": "v"}], "flag": True}},  # 1 against 1.0
        {**CONFIG, "nested": {"list": [1, {"k": "v"}], "flag": 1}},  # true against 1
        {**CONFIG, "nested": {"list": [{"k": "v"}, 1], "flag": True}},  # list order counts
    ],
    ids=["value", "added-key", "int-float", "bool-int", "list-order"],
)
def test_every_change_of_the_configuration_changes_the_digest(changed: dict[str, Any]) -> None:
    assert digest(changed) != digest(CONFIG)


def test_the_connector_type_is_part_of_the_digest() -> None:
    """Mutation 13: a digest of the configuration alone is the same for both types."""
    assert digest(CONFIG, "fake") != digest(CONFIG, "other")


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_nan_and_infinities_are_refused(value: float) -> None:
    with pytest.raises(ValueError, match="JSON compliant"):
        digest({"x": value})


def test_the_platform_secret_names_are_exactly_the_seven() -> None:
    assert (
        frozenset(
            {
                "database_password",
                "content_store_access_key",
                "content_store_secret_key",
                "operator_token",
                "operator_mcp_token",
                "caller_tokens",
                "search_password",
            }
        )
        == PLATFORM_SECRET_NAMES
    )
    assert platform_secret_names() == PLATFORM_SECRET_NAMES
    assert platform_secret_names("embed_token") == PLATFORM_SECRET_NAMES | {"embed_token"}


# --- effective_names -------------------------------------------------------------------------

CURRENT = "c" * 64
STALE = "5" * 64
REFERENCED = frozenset({"a_token", "b_token", "database_password"})


def binding(*names: str, config_digest: str = CURRENT) -> Binding:
    return Binding(uuid4(), frozenset(names), config_digest)


def test_no_binding_gives_nothing() -> None:
    assert effective_names(REFERENCED, None, CURRENT) == frozenset()


def test_a_binding_for_another_configuration_gives_nothing() -> None:
    """Mutation 1: ignoring the digest makes the stale binding effective."""
    assert effective_names(REFERENCED, binding("a_token", config_digest=STALE), CURRENT) == (
        frozenset()
    )


def test_a_name_bound_but_not_referenced_is_not_effective() -> None:
    """Mutation 2: returning the binding instead of the intersection gives ``c_token``."""
    assert effective_names(REFERENCED, binding("a_token", "c_token"), CURRENT) == {"a_token"}


def test_a_name_referenced_but_not_bound_is_not_effective() -> None:
    assert effective_names(REFERENCED, binding("b_token"), CURRENT) == {"b_token"}


def test_the_operator_token_is_never_effective() -> None:
    """M13-3 criterion 7: bound (by a row written past ``bind``) and referenced, still left out."""
    referenced = frozenset({"a_token", "operator_token"})
    bound = binding("a_token", "operator_token")
    assert effective_names(referenced, bound, CURRENT) == {"a_token"}


def test_the_search_password_is_never_effective() -> None:
    """M08-11 criterion 8: bound (by a row written past ``bind``) and referenced, still left out."""
    referenced = frozenset({"a_token", "search_password"})
    bound = binding("a_token", "search_password")
    assert effective_names(referenced, bound, CURRENT) == {"a_token"}


def test_a_platform_name_bound_and_referenced_is_never_effective() -> None:
    """Mutation 3: without the platform subtraction ``database_password`` is effective."""
    bound = binding("a_token", "database_password")
    assert effective_names(REFERENCED, bound, CURRENT) == {"a_token"}
    assert effective_names(REFERENCED, bound, CURRENT, settings_named="a_token") == (frozenset())


def test_the_binding_state_names_the_reason_and_nothing_else() -> None:
    referenced = frozenset({"a_token", "b_token"})
    current = binding("a_token", "b_token")
    assert binding_state(referenced, None, CURRENT, frozenset()) == "none"
    stale = binding("a_token", config_digest=STALE)
    assert binding_state(referenced, stale, CURRENT, frozenset()) == "outdated"
    partial = binding("a_token")
    assert binding_state(referenced, partial, CURRENT, frozenset({"a_token"})) == "partial"
    assert binding_state(referenced, current, CURRENT, referenced) is None
    assert binding_state(frozenset(), None, CURRENT, frozenset()) is None


def test_a_binding_repr_shows_the_source_id_and_the_count_only() -> None:
    held = Binding(uuid4(), frozenset({"canary_name_1", "canary_name_2"}), CURRENT)
    shown = repr(held) + str(held)
    assert str(held.source_id) in shown
    assert "2 names" in shown
    assert "canary_name" not in shown
    assert CURRENT not in shown


def test_a_reserved_name_is_effective_only_for_the_binding_s_own_source() -> None:
    """M13-2 criterion 3, the policy layer alone (decision 4): current, referenced and bound,
    another source's name and a malformed ``ui.`` name are still left out: ``partial``."""
    source_id = uuid4()
    own, foreign = source_secret_name(source_id, "token"), source_secret_name(uuid4(), "token")
    names = frozenset({own, foreign, "ui.x", "a_token"})
    binding = Binding(source_id, names, "d")
    effective = effective_names(names, binding, "d")
    assert effective == {own, "a_token"}
    assert binding_state(names, binding, "d", effective) == "partial"
    only_foreign = frozenset({foreign})
    assert effective_names(only_foreign, Binding(source_id, only_foreign, "d"), "d") == frozenset()
    assert effective_names(names, binding, "other") == frozenset()
    assert effective_names(names, binding, "d", own) == {"a_token"}
