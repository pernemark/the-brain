"""The table of the actions (M13-16 criterion 1): who carries each out, when a person confirms it,
and every key, bound and default of its steps. Pure.

Mutations: an unknown action treated as one without a person; ``test`` of an ``unconfirmed`` source
without a person; a default not filled in; a bound moved by one."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_request_policy as policy
from brain.core.operator_request_policy import InvalidSteps, needs_person_again, plan

Step = dict[str, Any]

EDIT: Step = {
    "action": "edit",
    "settings": {"base_url": "https://wiki.example.org", "spaces": ["A", {"b": [1, 1.5, None]}]},
    "schedule": "0 * * * *",
    "reconcile_schedule": None,
}
REPAIR: Step = {"action": "repair_content_store", "allow_missing": True, "allow_unknown": False}
# The table once more, written out: a step as it is asked, what it is with its defaults, who carries
# it out, whether a person confirms it over MCP, and whether it is about a source.
SOURCE_ID = "00000000-0000-4000-8000-00000000000a"
TABLE: dict[str, tuple[Step, Step, str, bool, bool]] = {
    "credentials": ({"fields": ["token", "user"]}, {}, "console", True, True),
    "approve": ({"references": ["console:token", "wiki.token"]}, {}, "console", True, True),
    "test": ({}, {"sample": 5, "timeout_seconds": 120}, "console", False, True),
    "enable": ({}, {}, "console", True, True),
    "edit": ({k: v for k, v in EDIT.items() if k != "action"}, {}, "console", True, True),
    "remove": ({}, {}, "console", True, True),
    "retire": ({"collection": "space A"}, {}, "console", True, True),
    "reinstate": ({"collection": "space A"}, {}, "console", True, True),
    "operator_add": ({"name": "operator-2"}, {}, "console", True, False),
    "operator_enable": ({"name": "operator-2"}, {}, "console", True, False),
    "operator_disable": ({"name": "operator-2"}, {}, "console", True, False),
    "identity_add": ({"name": "agent-2"}, {}, "console", True, False),
    "identity_enable": (
        {"name": "agent-2", "expected_digest": "0" * 64},
        {},
        *("console", True, False),
    ),
    "identity_set_sources": (
        {"name": "agent-2", "expected_digest": "0" * 64, "sources": ["docs"]},
        {},
        *("console", True, False),
    ),
    "identity_set_principals": (
        {"name": "agent-2", "expected_digest": "0" * 64, "principals": ["local:user/a"]},
        {},
        *("console", True, False),
    ),
    "reindex": ({}, {}, "worker", False, True),
    "check_index": ({}, {}, "worker", False, False),
    "rebuild_index": (
        {},
        {"lock_wait_seconds": 600, "grace_seconds": None},
        *("worker", True, False),
    ),
    "count_purge": ({}, {}, "runner", False, False),
    "purge": ({}, {}, "runner", True, False),
    "check_content_store": ({}, {}, "runner", False, False),
    "ensure_bucket": ({}, {}, "runner", False, False),
    "count_revisions": ({"source": SOURCE_ID, "item": "a/b.md"}, {}, "runner", False, False),
    "remove_revisions": (
        {"source": SOURCE_ID, "item": "a/b.md", "revisions": None, "expected_digest": "0" * 64},
        {},
        *("runner", True, False),
    ),
    "repair_content_store": (
        {"allow_missing": True, "allow_unknown": False},
        {},
        *("runner", True, False),
    ),
}


def asked(action: str, **changed: Any) -> Step:
    return {"action": action, **TABLE[action][0], **changed}


def refused(steps: object, *, channel: str = "mcp", unconfirmed: bool | None = False) -> bool:
    try:
        plan(steps, channel=channel, unconfirmed=unconfirmed)
    except InvalidSteps:
        return True
    return False


def test_the_table_has_every_action() -> None:
    assert policy.ACTIONS.keys() == TABLE.keys()


@pytest.mark.parametrize("unconfirmed", [False, True])
@pytest.mark.parametrize("channel", ["console", "mcp"])
@pytest.mark.parametrize("action", TABLE)
def test_each_action(action: str, channel: str, unconfirmed: bool) -> None:
    given, defaults, performer, person, source = TABLE[action]
    if action == "edit" and unconfirmed:  # that change is made directly
        assert refused([asked(action)], channel=channel, unconfirmed=True)
        return
    made = plan([asked(action)], channel=channel, unconfirmed=unconfirmed)
    assert made.steps == [{"action": action, **given, **defaults}]
    assert (made.performer, made.needs_source) == (performer, source)
    needs = person or (action == "test" and unconfirmed)
    assert made.needs_person is (needs and channel == "mcp")
    assert needs_person_again(made.steps, channel=channel, stored=needs) is made.needs_person


@pytest.mark.parametrize("action", TABLE)
def test_whether_the_source_is_unconfirmed_has_to_be_said_where_it_counts(action: str) -> None:
    for unknown in (None, 0, "no"):
        assert refused([asked(action)], unconfirmed=unknown) is (action in ("test", "edit"))  # type: ignore[arg-type]


def texts(count: int) -> list[str]:
    return [f"f{number}" for number in range(count)]


NUL, SURROGATE = "a\x00b", "a\ud800b"
# For each argument: values at its bounds, and those that are refused.
VALUES: dict[tuple[str, str], tuple[list[Any], list[Any]]] = {
    ("credentials", "fields"): (
        [["a"], texts(64), ["a" * 64]],
        [
            *([], texts(65), ["token", "token"], ["a" * 65], ["Token"], ["console:token"], [""]),
            *("token", ("token",), None, [None], [True], [["token"]], {"token": 1}),
        ],
    ),
    ("approve", "references"): (
        [["console:token"], texts(64), ["a" * 128], ["console:" + "a" * 64]],
        [
            *([], texts(65), ["console:token", "console:token"], ["a" * 129], ["console:"]),
            *(["console:Token"], ["console:" + "a" * 65], ["ui.0123.token"], ["../x"], ["a..b"]),
            *("wiki", None, [None], [["wiki"]]),
        ],
    ),
    ("test", "sample"): ([1, 20], [0, 21, -1, True, 5.0, "5", None, [5]]),
    ("test", "timeout_seconds"): ([1, 900], [0, 901, True, 120.0, "120", None]),
    ("edit", "settings"): (
        [{}, {"a": {"b": [{}, [], "x", 1, 1.5, True, None]}}],
        [
            *([], None, "x", 1, {"a": NUL}, {"a": [SURROGATE]}, {NUL: 1}, {1: "a"}),
            *({"a": float("nan")}, {"a": float("inf")}, {"a": ("x",)}, {"a": b"x"}, {"a": {1: 2}}),
        ],
    ),
    ("edit", "schedule"): ([None, "", "0 * * * *"], [0, True, NUL, SURROGATE, ["0 * * * *"]]),
    ("edit", "reconcile_schedule"): ([None, "0 2 * * *"], [0, False, NUL, {}]),
    **{
        (action, "collection"): (
            ["a", "a" * 2048, "\u00e9" * 1024],
            ["", "a" * 2049, "\u00e9" * 1025, NUL, SURROGATE, None, 1, True, ["a"]],
        )
        for action in ("retire", "reinstate")
    },
    **{
        (action, "name"): (
            ["a", "a" * 32, "operator-2"],
            ["", "a" * 33, "Operator", "2a", "a b", "a\n", None, 1, True, ["a"]],
        )
        for action in (
            *("operator_add", "operator_enable", "operator_disable"),
            *("identity_add", "identity_enable"),
            *("identity_set_sources", "identity_set_principals"),
        )
    },
    **{
        (action, "expected_digest"): (
            ["0" * 64, "f" * 64],
            ["", "0" * 63, "0" * 65, "F" * 64, "g" * 64, None, 1, ["0" * 64]],
        )
        for action in ("identity_enable", "identity_set_sources", "identity_set_principals")
    },
    **{
        (action, key): (
            [[], ["a"], texts(10_000)],  # no bound in number (M13-42)
            [["a", "a"], [""], [NUL], [SURROGATE], "a", None, [None], [["a"]]],
        )
        for action, key in (
            ("identity_set_sources", "sources"),
            ("identity_set_principals", "principals"),
        )
    },
    ("rebuild_index", "lock_wait_seconds"): ([1, 86_400], [0, 86_401, True, 600.0, "600", None]),
    ("rebuild_index", "grace_seconds"): ([0, 3_600, None], [-1, 3_601, True, False, 0.0, "0"]),
    ("repair_content_store", "allow_missing"): ([True, False], [0, 1, None, "true"]),
    ("repair_content_store", "allow_unknown"): ([True, False], [0, 1, None, "true"]),
    **{
        (action, "source"): (
            [SOURCE_ID],
            ["", "docs", SOURCE_ID.upper(), SOURCE_ID + "\n", None, 1, [SOURCE_ID]],
        )
        for action in ("count_revisions", "remove_revisions")
    },
    **{
        (action, "item"): (
            ["a", "a" * 2048, "\u00e9" * 1024],
            ["", "a" * 2049, "\u00e9" * 1025, NUL, SURROGATE, None, 1, True, ["a"]],
        )
        for action in ("count_revisions", "remove_revisions")
    },
    ("remove_revisions", "revisions"): (
        [None, [SOURCE_ID], [str(UUID(int=number)) for number in range(1, 101)]],
        [[], [str(UUID(int=number)) for number in range(101)], [SOURCE_ID] * 2, ["x"], "x", [None]],
    ),
    ("remove_revisions", "expected_digest"): (
        ["0" * 64, "f" * 64],
        ["", "0" * 63, "0" * 65, "F" * 64, "g" * 64, None, 1, ["0" * 64]],
    ),
}


def test_every_argument_has_its_bounds_here() -> None:
    known = {(name, key) for name, row in policy.ACTIONS.items() for key in row.arguments}
    assert known == VALUES.keys()


@pytest.mark.parametrize(("action", "key"), VALUES)
def test_each_bound_and_one_over_it(action: str, key: str) -> None:
    fitting, others = VALUES[action, key]
    for value in fitting:
        made = plan([asked(action, **{key: value})], channel="mcp", unconfirmed=False)
        assert made.steps[0][key] == value
    for value in others:
        assert refused([asked(action, **{key: value})]), value
        assert refused([asked(action, **{key: value})], channel="console"), value


@pytest.mark.parametrize("action", TABLE)
def test_a_missing_and_an_unknown_key(action: str) -> None:
    given, defaults, *_ = TABLE[action]
    for key in given:
        step = asked(action)
        del step[key]
        assert refused([step]), key
    for key in defaults:  # one alone may be left out too
        value = VALUES[action, key][0][0]
        made = plan([asked(action, **{key: value})], channel="mcp", unconfirmed=False)
        assert made.steps == [{"action": action, **given, **defaults, key: value}]
    for key in ("needs_person", "performer", "value", "password", "Action", ""):
        assert refused([asked(action, **{key: "x"})]), key


@pytest.mark.parametrize(
    "steps",
    [
        *([], None, "enable", {"action": "enable"}, ({"action": "enable"},)),
        *([None], ["enable"], [{}], [{"action": None}], [{"action": ["enable"]}]),
        *([{"action": "Enable"}], [{"action": "enable "}], [{"action": "confirm"}]),
        [{"action": "sync"}],
        [asked("credentials"), asked("approve"), asked("test"), asked("enable"), asked("enable")],
    ],
)
def test_what_is_no_list_of_known_steps(steps: object) -> None:
    assert refused(steps)
    assert refused(steps, channel="console")
    with pytest.raises(InvalidSteps):
        needs_person_again(steps, channel="mcp", stored=False)


ORDER = ("credentials", "approve", "test", "enable")


def test_which_steps_go_together() -> None:
    """Every two actions, and every subset of the setting up."""
    for first in TABLE:
        for second in TABLE:
            pair = [asked(first), asked(second)]
            fits = first in ORDER and second in ORDER and ORDER.index(first) < ORDER.index(second)
            assert refused(pair) is not fits, (first, second)
            assert refused(pair, channel="console") is not fits
            if fits:  # a person, also for a test of a source whose settings are confirmed
                made = plan(pair, channel="mcp", unconfirmed=False)
                assert made.needs_person
                assert (made.performer, made.needs_source) == ("console", True)
                assert needs_person_again(made.steps, channel="mcp", stored=False)
                assert not plan(pair, channel="console", unconfirmed=True).needs_person
    whole = [asked(action) for action in ORDER]
    assert [step["action"] for step in plan(whole, channel="mcp", unconfirmed=True).steps] == [
        *ORDER
    ]
    for left_out in range(4):
        assert not refused(whole[:left_out] + whole[left_out + 1 :])
    assert refused([*whole[:3], asked("purge")])


def test_another_channel_is_refused() -> None:
    for channel in ("", "MCP", "api", None):
        assert refused([asked("enable")], channel=channel)  # type: ignore[arg-type]
        with pytest.raises(InvalidSteps):
            needs_person_again([asked("test")], channel=channel, stored=False)  # type: ignore[arg-type]


def test_a_test_alone_gives_what_is_stored_and_every_other_step_does_not() -> None:
    for stored in (False, True):
        assert needs_person_again([asked("test")], channel="mcp", stored=stored) is stored
        assert needs_person_again([asked("purge")], channel="mcp", stored=stored)
        assert not needs_person_again([asked("count_purge")], channel="mcp", stored=stored)
        for action in ("test", "purge"):
            assert not needs_person_again([asked(action)], channel="console", stored=stored)


def test_no_message_and_no_repr_has_a_value() -> None:
    canary = "canary-7f3a"
    steps = [asked("edit", settings={"base_url": canary})]
    assert canary not in repr(plan(steps, channel="mcp", unconfirmed=False))
    for bad in (
        [asked("edit", settings={"base_url": canary, "x": NUL})],
        [asked("enable", **{canary: canary})],
        [{"action": canary}],
        [asked("operator_add", name=canary + "!")],
    ):
        with pytest.raises(InvalidSteps) as caught:
            plan(bad, channel="mcp", unconfirmed=False)
        assert canary not in repr(caught.value)


def test_settings_that_are_nested_deeply_are_looked_at() -> None:
    settings: dict[str, Any] = {}
    for _ in range(50_000):
        settings = {"a": settings}
    assert not refused([asked("edit", settings=settings)])
