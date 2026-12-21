"""The Confluence permission mapping (M06-1 criteria 3, 4, 6, 7, 10, 12 and 14).

Synthetic: invented users, groups and spaces on ``wiki.example.org`` (RFC 2606); restriction
payloads follow the public Confluence Data Center REST documentation's shape.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from brain.connectors.confluence import (
    NAMESPACE,
    NO_RESTRICTION,
    REASONS,
    AccessInput,
    AccessResult,
    map_access,
    parse_restrictions,
)
from brain.core.connector_api import (
    ItemGone,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    check_namespaces,
)
from brain.testing.connector_contract_evidence import check_evidence
from tests.connectors.confluence.builders import (
    access,
    at,
    grants,
    group_id,
    membership,
    node,
    site,
    space,
    state,
    user,
    user_id,
)
from tests.connectors.confluence.cases import all_raising, failing

PUBLIC = "public"


def names(result: AccessResult) -> set[str]:
    return set(result.evidence.principal_strings())


def reasons(result: AccessResult) -> dict[str, int]:
    return dict(result.reasons)


# --- criterion 3: statuses ---------------------------------------------------------------------

GONE = [case for case in failing() if case[2] is ItemGone]


@pytest.mark.parametrize(("label", "value", "expected"), GONE, ids=[c[0] for c in GONE])
def test_gone_statuses_raise_item_gone(label: str, value: object, expected: type) -> None:
    with pytest.raises(ItemGone) as caught:
        map_access(value)  # type: ignore[arg-type]
    assert type(caught.value) is ItemGone, label
    assert len(GONE) == 9


def test_archived_is_mapped_like_current() -> None:
    restricted = grants(groups=["dev"])
    current = access(
        node("c", restricted, kind="attachment"),
        container=node("k", restricted),
        ancestors=[node("a", restricted)],
        space_value=space(grants(groups=["dev", "staff"])),
    )
    expected = {group_id("dev")}
    assert names(map_access(current)) == expected
    archived = [
        replace(current, content=replace(current.content, status="archived")),
        replace(current, container=replace(current.container, status="archived")),  # type: ignore[type-var]
        replace(current, ancestors=(replace(current.ancestors[0], status="archived"),)),
        replace(current, space=replace(current.space, status="archived")),
    ]
    for value in archived:
        assert names(map_access(value)) == expected


@pytest.mark.parametrize(
    "value",
    [
        access(node("c", status="historical")),
        access(node("c", status="superseded")),
        access(node("c"), ancestors=[node("a", status="trashed")]),
        access(node("c"), space_value=space(status="unknown")),
        access(node("c", kind="comment"), container=node("k", status="historical")),
    ],
    ids=["historical", "invented", "ancestor trashed", "space unknown", "container historical"],
)
def test_unknown_status_is_unknown(value: AccessInput) -> None:
    with pytest.raises(PermissionUnknown):
        map_access(value)


# --- criterion 4: levels and soundness --------------------------------------------------------


def test_unrestricted_page_gets_the_space_grants() -> None:
    result = map_access(
        access(
            node("c"),
            ancestors=[node("a"), node("b")],
            space_value=space(grants(["alice"], ["staff", "dev"])),
        )
    )
    assert names(result) == {group_id("staff"), group_id("dev"), user_id("alice")}
    assert result.exact is True


def test_group_on_every_level_is_emitted() -> None:
    result = map_access(
        access(
            node("c", grants(groups=["dev", "ops"])),
            ancestors=[node("a", grants(groups=["dev", "staff"]))],
            space_value=space(grants(groups=["staff", "dev"])),
            memberships=[membership("staff", []), membership("ops", [])],
        )
    )
    assert names(result) == {group_id("dev")}
    assert result.exact is True


@pytest.mark.parametrize("missing", ["space", "ancestor", "item"])
def test_group_missing_from_one_level_is_not_emitted(missing: str) -> None:
    def level(name: str) -> list[str]:
        return ["other"] if name == missing else ["dev", "other"]

    result = map_access(
        access(
            node("c", grants(groups=level("item"))),
            ancestors=[node("a", grants(groups=level("ancestor")))],
            space_value=space(grants(groups=level("space"))),
        )
    )
    assert group_id("dev") not in names(result)
    assert names(result) == {group_id("other")}


def test_inherited_restriction_from_a_grandparent_applies() -> None:
    result = map_access(
        access(
            node("c"),
            ancestors=[node("g", grants(groups=["dev"])), node("p")],
            space_value=space(grants(groups=["staff", "dev"])),
            memberships=[membership("staff", ["s1"])],
        )
    )
    assert names(result) == {group_id("dev")}


def test_only_the_nearest_restriction_is_not_enough() -> None:
    result = map_access(
        access(
            node("c"),
            ancestors=[node("g", grants(groups=["dev"])), node("p", grants(groups=["dev", "ops"]))],
            space_value=space(grants(groups=["dev", "ops"])),
        )
    )
    assert names(result) == {group_id("dev")}


def test_edit_restriction_does_not_restrict_viewing() -> None:
    payload = {
        "read": {
            "operation": "read",
            "restrictions": {
                "user": {"results": [], "start": 0, "limit": 100, "size": 0},
                "group": {"results": [], "start": 0, "limit": 100, "size": 0},
            },
        },
        "update": {
            "operation": "update",
            "restrictions": {
                "user": {
                    "results": [{"type": "known", "userKey": "bob"}],
                    "start": 0,
                    "limit": 100,
                    "size": 1,
                },
                "group": {"results": [], "start": 0, "limit": 100, "size": 0},
            },
        },
    }
    result = map_access(
        access(node("c", parse_restrictions(payload)), space_value=space(grants(groups=["staff"])))
    )
    assert names(result) == {group_id("staff")}


def test_user_qualifies_through_membership() -> None:
    result = map_access(
        access(
            node("c", grants(["alice"])),
            space_value=space(grants(groups=["staff"])),
            memberships=[membership("staff", ["alice", "bob"])],
        )
    )
    assert names(result) == {user_id("alice")}
    assert result.exact is True


def test_user_without_membership_data_is_dropped() -> None:
    result = map_access(
        access(node("c", grants(["alice", "bob"])), space_value=space(grants(groups=["staff"])))
    )
    assert names(result) == set()
    assert result.exact is False
    assert reasons(result) == {"membership_unknown": 1}


def test_member_of_emitted_group_is_not_repeated() -> None:
    result = map_access(
        access(
            node("c", grants(["alice"], ["dev"])),
            space_value=space(grants(["alice"], ["dev"])),
            memberships=[membership("dev", ["alice"])],
        )
    )
    assert names(result) == {group_id("dev")}


def test_inactive_or_unknown_user_is_dropped() -> None:
    space_value = space(grants([user("alice", False), user("bob", None), "carol"]))
    result = map_access(access(node("c"), space_value=space_value))
    assert names(result) == {user_id("carol")}
    assert reasons(result) == {"user_state_unknown": 1}
    by_state = map_access(
        access(
            node("c"),
            space_value=space(grants([user("bob", None)])),
            user_states=[state("bob", True)],
        )
    )
    assert names(by_state) == {user_id("bob")}
    deactivated = map_access(
        access(
            node("c"),
            space_value=space(grants(["bob"])),
            user_states=[state("bob", False)],
        )
    )
    assert names(deactivated) == set()


# --- criterion 6: anonymous and public --------------------------------------------------------


def test_anonymous_space_without_restrictions_is_public() -> None:
    result = map_access(
        access(
            node("c"),
            ancestors=[node("a")],
            space_value=space(grants(["alice"], ["staff"]), anonymous=True),
            site_value=site(True),
        )
    )
    assert names(result) == {PUBLIC}
    assert result.exact is True


@pytest.mark.parametrize("where", ["ancestor", "item"])
def test_anonymous_with_any_restriction_is_not_public(where: str) -> None:
    restricted = grants(groups=["staff"])
    result = map_access(
        access(
            node("c", restricted if where == "item" else NO_RESTRICTION),
            ancestors=[node("a", restricted if where == "ancestor" else NO_RESTRICTION)],
            space_value=space(grants(groups=["staff"]), anonymous=True),
            site_value=site(True),
        )
    )
    assert names(result) == {group_id("staff")}


@pytest.mark.parametrize("enabled", [False, None])
def test_site_anonymous_off_or_unknown_is_not_public(enabled: bool | None) -> None:
    result = map_access(
        access(
            node("c"),
            space_value=space(grants(groups=["staff"]), anonymous=True),
            site_value=site(enabled),
        )
    )
    assert names(result) == {group_id("staff")}
    assert result.exact is (enabled is False)
    if enabled is None:
        assert reasons(result) == {"anonymous_unknown": 1}


def test_anonymous_never_satisfies_a_restriction() -> None:
    payload = {
        "read": {
            "operation": "read",
            "restrictions": {
                "user": {
                    "results": [{"type": "anonymous"}],
                    "start": 0,
                    "limit": 100,
                    "size": 1,
                },
                "group": {"results": [], "start": 0, "limit": 100, "size": 0},
            },
        }
    }
    result = map_access(
        access(
            node("c", parse_restrictions(payload)),
            space_value=space(grants(groups=["staff"]), anonymous=True),
            site_value=site(True),
        )
    )
    assert names(result) == set()


def _public_conditions(value: AccessInput) -> bool:
    chain = [*value.ancestors, value.container, value.content]
    unrestricted = all(n is None or n.restriction is NO_RESTRICTION for n in chain)
    return value.site.enabled is True and value.space.anonymous is True and unrestricted


def _returning_inputs() -> list[AccessInput]:
    rng = random.Random(6)
    found = []
    for _ in range(400):
        restrictions = [None, grants(groups=["staff"]), grants(["alice"])]
        chosen = [rng.choice(restrictions) for _ in range(3)]
        found.append(
            access(
                node("c", chosen[0] or NO_RESTRICTION),
                ancestors=[node("a", chosen[1] or NO_RESTRICTION)],
                container=None,
                space_value=space(grants(["alice"], ["staff"]), anonymous=rng.random() < 0.7),
                site_value=site(rng.choice([True, False, None])),
            )
        )
    return found


def test_no_error_path_gives_public() -> None:
    for label, value, expected in all_raising():
        with pytest.raises(expected):
            map_access(value)  # type: ignore[arg-type]
        del label
    seen_public = 0
    for value in _returning_inputs():
        result = map_access(value)
        if PUBLIC in names(result):
            seen_public += 1
            assert _public_conditions(value)
            assert names(result) == {PUBLIC}
        else:
            assert not _public_conditions(value)
    assert seen_public > 0


# --- criterion 7: unknown restrictions and bounds ---------------------------------------------


@pytest.mark.parametrize("where", ["item", "ancestor", "container"])
def test_unknown_restriction_state_is_unknown(where: str) -> None:
    content = node("c", None if where in ("item", "container") else NO_RESTRICTION)
    value = access(content, ancestors=[node("a", None if where == "ancestor" else NO_RESTRICTION)])
    if where == "container":
        value = access(
            node("c", kind="attachment"), container=node("k", None), ancestors=[node("a")]
        )
    with pytest.raises(PermissionUnknown):
        map_access(value)


@pytest.mark.parametrize("where", ["item", "ancestor"])
def test_incomplete_empty_listing_is_unknown(where: str) -> None:
    empty = grants(complete=False)
    value = access(
        node("c", empty if where == "item" else NO_RESTRICTION),
        ancestors=[node("a", empty if where == "ancestor" else NO_RESTRICTION)],
    )
    with pytest.raises(PermissionUnknown):
        map_access(value)


def test_incomplete_listing_keeps_listed_entries_and_is_inexact() -> None:
    result = map_access(
        access(
            node("c", grants(groups=["staff"], complete=False)),
            space_value=space(grants(groups=["staff"])),
        )
    )
    assert names(result) == {group_id("staff")}
    assert result.exact is False
    assert reasons(result) == {"listing_incomplete": 1}


def test_level_with_only_unrepresentable_entries_stays() -> None:
    result = map_access(
        access(
            node("c", grants([user(None), user(None)])),
            space_value=space(grants(["alice"], ["staff"])),
        )
    )
    assert names(result) == set()
    assert result.exact is False
    assert reasons(result)["user_key_missing"] == 2


def test_empty_user_key_is_inexact() -> None:
    """An empty-string ``userKey`` counts as missing (M06-2 criterion 14 (d))."""
    result = map_access(
        access(
            node("c", grants([user(""), user("alice")], ["staff"])),
            space_value=space(grants(["alice"], ["staff"])),
            user_states=[state("alice")],
        )
    )
    assert names(result) == {group_id("staff"), user_id("alice")}
    assert result.exact is False
    assert reasons(result)["user_key_missing"] == 1


def test_unrepresentable_group_members_are_users() -> None:
    """A sound group whose id cannot be represented covers nobody: its members still qualify
    as users (M06-2 criterion 14 (f))."""
    long = "x" * 600
    result = map_access(
        access(
            node("c", grants(groups=[long])),
            space_value=space(grants(groups=[long])),
            memberships=[membership(long, ["alice", "bob"])],
            user_states=[state("alice"), state("bob", active=False)],
        )
    )
    assert names(result) == {user_id("alice")}
    assert reasons(result)["id_unrepresentable"] == 1
    assert result.exact is False


def test_bounds() -> None:
    ancestors = [node(f"a{i}") for i in range(1000)]
    assert names(map_access(access(node("c"), ancestors=ancestors))) == {group_id("staff")}
    with pytest.raises(PermissionUnknown):
        map_access(access(node("c"), ancestors=[*ancestors, node("a1000")]))
    many = [f"g{i}" for i in range(10_000)]
    result = map_access(access(node("c"), space_value=space(grants(groups=many))))
    assert len(result.evidence.principals) == 10_000
    with pytest.raises(PermissionUnknown):
        map_access(access(node("c"), space_value=space(grants(groups=[*many, "g10000"]))))


# --- criterion 10: namespace confinement ------------------------------------------------------


def test_names_cannot_spoof_another_namespace() -> None:
    spoofs = [
        "github:team/x",
        "user:id/x",
        "public",
        "x\npublic",
        "confluence:group/wiki.example.org/admins",
        "service:name/x",
        " public",
    ]
    space_value = space(grants([*spoofs, "public"], [s.lower() for s in spoofs]))
    result = map_access(access(node("c"), space_value=space_value))
    check_namespaces(result.evidence, frozenset({NAMESPACE}))
    assert PUBLIC not in names(result)
    prefix_group = "confluence:group/wiki.example.org/"
    prefix_user = "confluence:user/wiki.example.org/"
    for principal in result.evidence.principals:
        assert principal.namespace == "confluence"
        assert principal.kind in ("user", "group")
        value = principal.value
        rest = value.removeprefix(prefix_group).removeprefix(prefix_user)
        assert "/" not in rest
    assert len(result.evidence.principals) == len(spoofs) * 2


# --- criterion 12: freshness ------------------------------------------------------------------

PARTS = ["space", "site", "ancestor", "container", "item", "membership", "user_state"]


def _timed(oldest: str, moment: datetime) -> AccessInput:
    def when(part: str) -> datetime:
        return moment if part == oldest else at(30)

    return access(
        node("c", kind="attachment", read_at=when("item")),
        container=node("k", read_at=when("container")),
        ancestors=[node("a", read_at=when("ancestor"))],
        space_value=space(grants(["alice"], ["staff"]), read_at=when("space")),
        site_value=site(False, when("site")),
        memberships=[membership("staff", ["bob"], read_at=when("membership"))],
        user_states=[state("alice", True, when("user_state"))],
    )


@pytest.mark.parametrize("oldest", PARTS)
def test_read_at_is_the_oldest_part(oldest: str) -> None:
    eastern = datetime(2026, 1, 1, 3, 0, tzinfo=timezone(timedelta(hours=5)))  # 22:00 UTC before
    result = map_access(_timed(oldest, eastern))
    read_at = result.evidence.read_at
    assert read_at == datetime(2025, 12, 31, 22, 0, tzinfo=UTC)
    assert type(read_at) is datetime
    assert read_at.tzinfo is UTC


@pytest.mark.parametrize("part", PARTS)
def test_future_part_is_unknown(part: str) -> None:
    with pytest.raises(PermissionUnknown):
        map_access(_timed(part, datetime.now(UTC) + timedelta(minutes=5)))


# --- criterion 14: the result type ------------------------------------------------------------


def test_result_types() -> None:
    samples = [
        access(node("c"), space_value=space(grants(["alice"], ["staff"]))),
        access(node("c", grants([user(None)])), space_value=space(grants(["alice"]))),
        access(node("c"), space_value=space(grants(), anonymous=True), site_value=site(True)),
    ]
    for value in samples:
        result = map_access(value)
        assert type(result) is AccessResult
        assert type(result.evidence) is PermissionEvidence
        assert type(result.exact) is bool
        assert type(result.evidence.principals) is frozenset
        assert all(type(p) is Principal for p in result.evidence.principals)
        assert type(result.reasons) is tuple
        for reason, count in result.reasons:
            assert reason in REASONS
            assert type(count) is int
            assert count > 0
        assert result.exact is (not result.reasons)
        check_evidence(result.evidence, "sample", frozenset({"confluence"}), None, denied=False)
    dropped = map_access(samples[1])
    assert dropped.exact is False
    assert dropped.evidence.principals == frozenset()
