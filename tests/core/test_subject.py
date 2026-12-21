"""``Subject`` (M03-1 criteria 1, 2 and 7): who a caller is, in principal terms.

The subject's own principal is always added, ``public`` never is, and a subject cannot hold a
platform principal other than its own. Synthetic values only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.core.connector_api import (
    PermissionEvidence,
    Registry,
    RegistryError,
)
from brain.core.principals import (
    PUBLIC,
    InvalidPrincipal,
    Principal,
    Subject,
    own_principal,
    parse_principal,
)
from brain.testing.fake_connector import FakeBackend, FakeConnector
from tests.core.catalog.helpers import past

P = parse_principal


# --- criterion 2: own principal, never public -----------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "identity", "own"),
    [
        ("service", "indexer", "service:name/indexer"),
        ("service", "a", "service:name/a"),
        ("service", "x" * 32, "service:name/" + "x" * 32),
        ("user", "u-1001", "user:id/u-1001"),
        ("user", "åsa", "user:id/åsa"),
        ("user", "Upper/with:colon", "user:id/Upper/with:colon"),
    ],
)
def test_the_constructor_adds_the_own_principal(kind: Any, identity: str, own: str) -> None:
    subject = Subject(kind, identity, frozenset())
    assert subject.principals == frozenset({P(own)})
    assert subject.own_principal == P(own)
    assert own_principal(kind, identity) == P(own)


def test_a_subject_with_only_its_own_principal_is_valid_and_has_no_public() -> None:
    subject = Subject("user", "u-1", frozenset())
    assert len(subject.principals) == 1
    assert P(PUBLIC) not in subject.principals
    assert all(not principal.is_public for principal in subject.principals)


def test_given_principals_are_kept_and_the_own_one_added() -> None:
    held = frozenset({P("fake:group/eng"), P("wiki:group/eng")})
    subject = Subject("service", "indexer", held)
    assert subject.principals == held | {P("service:name/indexer")}
    assert P(PUBLIC) not in subject.principals


def test_giving_the_own_principal_explicitly_is_harmless() -> None:
    subject = Subject("user", "u-1", frozenset({P("user:id/u-1")}))
    assert subject.principals == frozenset({P("user:id/u-1")})


def test_public_given_explicitly_is_refused() -> None:
    with pytest.raises(InvalidPrincipal):
        Subject("user", "u-1", frozenset({P(PUBLIC)}))


@pytest.mark.parametrize(
    ("kind", "identity", "other"),
    [
        ("user", "u-1", "service:name/indexer"),  # a user can never hold a service's principal
        ("user", "u-1", "user:id/u-2"),  # nor another user's
        ("service", "indexer", "user:id/u-1"),  # nor a service a user's
        ("service", "indexer", "service:name/admin"),
        ("service", "indexer", "service:id/indexer"),  # wrong kind in the platform namespace
    ],
)
def test_other_platform_principals_are_refused(kind: Any, identity: str, other: str) -> None:
    with pytest.raises(InvalidPrincipal):
        Subject(kind, identity, frozenset({P(other)}))


@pytest.mark.parametrize(
    ("kind", "identity"),
    [
        ("admin", "x"),
        ("Service", "indexer"),
        ("USER", "u-1"),
        ("public", "x"),
        ("", "x"),
        ("service", ""),
        ("service", "Indexer"),  # service names are lower-case ASCII names
        ("service", "indexer\u0435"),  # Cyrillic look-alike
        ("service", "\uff49\uff4e\uff44\uff45\uff58\uff45\uff52"),  # fullwidth look-alike
        ("service", "indexer/x"),
        ("service", "x" * 33),
        ("user", ""),
        ("user", "u 1"),
        ("user", "u-1 "),
        ("user", "u,1"),
        ("user", "u\u200b1"),
        ("user", "x" * 257),
        ("user", "e\u0301"),  # not NFC
    ],
)
def test_invalid_kinds_and_identities_are_refused(kind: Any, identity: str) -> None:
    with pytest.raises(InvalidPrincipal) as info:
        Subject(kind, identity, frozenset())
    assert identity not in str(info.value) or not identity


@pytest.mark.parametrize("bad", [None, 1, b"service", ["user"]])
def test_non_string_kind_or_identity_is_refused(bad: Any) -> None:
    with pytest.raises(InvalidPrincipal):
        Subject(bad, "u-1", frozenset())
    with pytest.raises(InvalidPrincipal):
        Subject("user", bad, frozenset())


@pytest.mark.parametrize(
    "principals",
    ["fake:group/x", b"fake:group/x", frozenset({"fake:group/x"}), [None], 5],
)
def test_principals_must_be_principal_values(principals: Any) -> None:
    with pytest.raises(InvalidPrincipal):
        Subject("user", "u-1", principals)


def test_an_altered_principal_is_parsed_again() -> None:
    forged = P("fake:group/x")
    object.__setattr__(forged, "value", "public")
    with pytest.raises(InvalidPrincipal):
        Subject("user", "u-1", frozenset({forged}))
    forged_ns = P("fake:group/x")
    object.__setattr__(forged_ns, "namespace", "fake")
    object.__setattr__(forged_ns, "value", "service:name/indexer")
    with pytest.raises(InvalidPrincipal):
        Subject("user", "u-1", frozenset({forged_ns}))


def test_repr_hides_identity_and_principals() -> None:
    subject = Subject("user", "sentinel-user-5e1f", frozenset({P("fake:group/sentinel-g")}))
    assert "sentinel" not in repr(subject)


def test_a_subject_is_immutable() -> None:
    subject = Subject("user", "u-1", frozenset())
    with pytest.raises(AttributeError):
        subject.principals = frozenset({P(PUBLIC)})  # type: ignore[misc]


# --- criterion 1: every subject principal parses; reserved namespaces still refused ---------------


@pytest.mark.parametrize(
    ("kind", "identity", "held"),
    [
        ("service", "indexer", {"fake:group/eng", "wiki:space/doc"}),
        ("user", "u-1", {"fake:group/a"}),
        ("user", "åsa", set()),
    ],
)
def test_every_subject_principal_parses(kind: Any, identity: str, held: set[str]) -> None:
    subject = Subject(kind, identity, frozenset(P(value) for value in held))
    for principal in subject.principals:
        assert parse_principal(principal.value) == principal
        assert type(principal) is Principal


@pytest.mark.parametrize("namespace", ["service", "user", "public"])
def test_a_connector_still_cannot_declare_a_reserved_namespace(namespace: str) -> None:
    """Regression (M02-2): building subjects in ``service``/``user`` changes no connector rule."""
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.register(
            "fake",
            lambda: FakeConnector(FakeBackend(), principal_namespaces=frozenset({namespace})),
        )


@pytest.mark.parametrize("value", ["service:name/indexer", "user:id/u-1"])
def test_connector_evidence_still_refuses_a_subject_principal(value: str) -> None:
    """A subject's own principal can never arrive as connector evidence (M02-2)."""
    with pytest.raises(InvalidPrincipal):
        PermissionEvidence([value], past())
    with pytest.raises(InvalidPrincipal):
        PermissionEvidence([Subject("user", "u-1", frozenset()).own_principal], past())
