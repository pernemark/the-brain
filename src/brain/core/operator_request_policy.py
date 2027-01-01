"""What an operator may ask for in a request, and which of it a person confirms first
(``docs/work/M13-16.md`` decision 4; the shapes are the table "Steps" of ``docs/work/M13-18.md``).
Pure.

:func:`plan` takes the steps as they were asked and gives them with the defaults filled in, with
the process that carries them out and whether a person confirms them first. Whoever asks says over
which channel and, where it counts, whether the source is ``unconfirmed``; never whether a person
is needed. Everything that is not in the table is refused: an action, a key, a value out of its
bounds, another order. What a step says about a source (that its settings name this credential) is
held against the source by the caller.

No argument is for the value of a credential: ``credentials`` takes names of fields. A message is
fixed text and repeats no value.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from brain.core import text_policy
from brain.core.principals import is_name
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import is_field, is_reserved

CONSOLE: Final = "console"
MCP: Final = "mcp"
CHANNELS: Final = (CONSOLE, MCP)
WORKER: Final = "worker"
RUNNER: Final = "runner"
PERFORMERS: Final = (CONSOLE, WORKER, RUNNER)

MAX_STEPS: Final = 4
MAX_NAMES: Final = 64
MAX_REVISIONS: Final = 100
_UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CONSOLE_NAME: Final = "console:"
# The only actions that go together, in this order.
_SETTING_UP: Final = ("credentials", "approve", "test", "enable")
_REQUIRED: Final = object()


class InvalidSteps(ValueError):
    """The steps are not what a request may hold."""


@dataclass(frozen=True)
class Action:
    """One row of the table: who carries it out, whether a person confirms it over MCP, whether it
    is about a source, and its arguments, each with its check and its default."""

    performer: str
    person: bool
    source: bool
    arguments: Mapping[str, tuple[Callable[[object], bool], object]] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    """Steps that a request may hold."""

    steps: list[dict[str, Any]] = field(repr=False)
    performer: str
    needs_person: bool
    needs_source: bool


def _number(low: int, high: int, *, or_null: bool = False) -> Callable[[object], bool]:
    """An ``int`` in the bounds; ``True`` is none."""
    return lambda value: (
        (value is None and or_null) or (type(value) is int and low <= value <= high)
    )


def _names(check: Callable[[object], bool]) -> Callable[[object], bool]:
    """1 to 64 names, each once."""

    def checked(value: object) -> bool:
        return (
            type(value) is list
            and 1 <= len(value) <= MAX_NAMES
            and all(check(name) for name in value)
            and len(set(value)) == len(value)
        )

    return checked


def _is_reference(value: object) -> bool:
    """``console:<field>``, or the name of a file that the deployment mounts."""
    if type(value) is str and value.startswith(_CONSOLE_NAME):
        return is_field(value.removeprefix(_CONSOLE_NAME))
    return is_secret_name(value) and not is_reserved(value)


def _is_text(value: object) -> bool:
    """Text that the database can hold. How long it may be is the bound of all steps together."""
    return type(value) is str and text_policy.text_ok(value, 4 * len(value))


def _is_settings(value: object) -> bool:
    """A JSON object, looked at without recursion."""
    if type(value) is not dict:
        return False
    left: list[object] = [value]
    while left:
        item = left.pop()
        if type(item) is dict:
            if not all(_is_text(key) for key in item):
                return False
            left.extend(item.values())
        elif type(item) is list:
            left.extend(item)
        elif type(item) is float:
            if not math.isfinite(item):
                return False
        elif not (item is None or type(item) in (bool, int) or _is_text(item)):
            return False
    return True


def _is_schedule(value: object) -> bool:
    return value is None or _is_text(value)


def _is_collection(value: object) -> bool:
    return value != "" and text_policy.text_ok(value, text_policy.MAX_KEY_BYTES)


def _is_operator(value: object) -> bool:
    return type(value) is str and is_name(value)


def _is_flag(value: object) -> bool:
    return type(value) is bool


def _is_digest(value: object) -> bool:
    return type(value) is str and len(value) == 64 and set(value) <= set("0123456789abcdef")


def _is_source(value: object) -> bool:
    return type(value) is str and _UUID.fullmatch(value) is not None


def _is_revisions(value: object) -> bool:
    """1 to 100 revision ids, each once, or None: all earlier ones."""
    return value is None or (
        type(value) is list
        and 1 <= len(value) <= MAX_REVISIONS
        and all(_is_source(each) for each in value)
        and len(set(value)) == len(value)
    )


def _scope(value: object) -> bool:
    """Texts, each once; none at all is a value: it means nothing. How many is no bound of its own
    (M13-42): the bytes of the step that holds them are (``MAX_STEPS_BYTES`` beside the queue)."""
    return (
        type(value) is list
        and all(_is_text(each) and each != "" for each in value)
        and len(set(value)) == len(value)
    )


# The item of a source, named by the step: such a request has no source of its own (M12-111).
_ITEM: Final = {"source": (_is_source, _REQUIRED), "item": (_is_collection, _REQUIRED)}
_COLLECTION: Final = {"collection": (_is_collection, _REQUIRED)}
_OPERATOR: Final = {"name": (_is_operator, _REQUIRED)}
_AS_READ: Final = {**_OPERATOR, "expected_digest": (_is_digest, _REQUIRED)}

ACTIONS: Final[Mapping[str, Action]] = {
    "credentials": Action(CONSOLE, True, True, {"fields": (_names(is_field), _REQUIRED)}),
    "approve": Action(CONSOLE, True, True, {"references": (_names(_is_reference), _REQUIRED)}),
    # A person when the source is `unconfirmed`, or with another step beside it.
    "test": Action(
        *(CONSOLE, False, True),
        {"sample": (_number(1, 20), 5), "timeout_seconds": (_number(1, 900), 120)},
    ),
    "enable": Action(CONSOLE, True, True),
    "edit": Action(
        *(CONSOLE, True, True),
        {
            "settings": (_is_settings, _REQUIRED),
            "schedule": (_is_schedule, _REQUIRED),
            "reconcile_schedule": (_is_schedule, _REQUIRED),
        },
    ),
    "remove": Action(CONSOLE, True, True),
    "retire": Action(CONSOLE, True, True, _COLLECTION),
    "reinstate": Action(CONSOLE, True, True, _COLLECTION),
    "operator_add": Action(CONSOLE, True, False, _OPERATOR),
    "operator_enable": Action(CONSOLE, True, False, _OPERATOR),
    "operator_disable": Action(CONSOLE, True, False, _OPERATOR),
    # A service identity that reads content (M12-85). Each is what widens; narrowing is direct.
    "identity_add": Action(CONSOLE, True, False, _OPERATOR),
    "identity_enable": Action(CONSOLE, True, False, _AS_READ),
    "identity_set_sources": Action(
        *(CONSOLE, True, False), {**_AS_READ, "sources": (_scope, _REQUIRED)}
    ),
    "identity_set_principals": Action(
        *(CONSOLE, True, False), {**_AS_READ, "principals": (_scope, _REQUIRED)}
    ),
    "reindex": Action(WORKER, False, True),
    "check_index": Action(WORKER, False, False),
    "rebuild_index": Action(
        *(WORKER, True, False),
        {
            "lock_wait_seconds": (_number(1, 86_400), 600),
            "grace_seconds": (_number(0, 3_600, or_null=True), None),
        },
    ),
    "count_purge": Action(RUNNER, False, False),
    "purge": Action(RUNNER, True, False),
    "count_revisions": Action(RUNNER, False, False, _ITEM),
    "remove_revisions": Action(
        *(RUNNER, True, False),
        {
            **_ITEM,
            "revisions": (_is_revisions, _REQUIRED),
            "expected_digest": (_is_digest, _REQUIRED),
        },
    ),
    "check_content_store": Action(RUNNER, False, False),
    "ensure_bucket": Action(RUNNER, False, False),
    "repair_content_store": Action(
        *(RUNNER, True, False),
        {"allow_missing": (_is_flag, _REQUIRED), "allow_unknown": (_is_flag, _REQUIRED)},
    ),
}


def _filled(step: object) -> dict[str, Any]:
    """The step with its defaults."""
    action = step.get("action") if type(step) is dict else None
    if type(step) is not dict or type(action) is not str or action not in ACTIONS:
        raise InvalidSteps("a step has no action that is known")
    arguments = ACTIONS[action].arguments
    if not step.keys() - {"action"} <= arguments.keys():
        raise InvalidSteps("a step has a key that its action does not have")
    filled: dict[str, Any] = {"action": action}
    for name, (check, default) in arguments.items():
        value = step.get(name, default)
        if not check(value):
            raise InvalidSteps("a step lacks an argument, or has one out of its bounds")
        filled[name] = value
    return filled


def _checked(steps: object) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
    """The steps with their defaults, and their actions."""
    if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
        raise InvalidSteps("a request has one to four steps")
    filled = [_filled(step) for step in steps]
    actions = tuple(step["action"] for step in filled)
    # All of the setting up, so of one performer and about a source; and each once, in the order.
    if len(actions) > 1 and actions != tuple(a for a in _SETTING_UP if a in actions):
        raise InvalidSteps("these steps do not go together in this order")
    return filled, actions


def _person(actions: tuple[str, ...], channel: str, untouched: bool) -> bool:
    """Whether a person confirms these; ``untouched``: nobody has confirmed the settings."""
    if channel == CONSOLE:
        return False
    if actions == ("test",):
        return untouched
    return any(ACTIONS[action].person for action in actions)


def plan(steps: object, *, channel: str, unconfirmed: bool | None) -> Plan:
    """The steps as a request holds them, or :class:`InvalidSteps`.

    ``unconfirmed`` is that of the source, read under its row lock. ``test`` and ``edit`` need it;
    None says that it was not read. An ``edit`` of an ``unconfirmed`` source is made directly, so
    it is no request.
    """
    if channel not in CHANNELS:
        raise InvalidSteps("the channel is not known")
    filled, actions = _checked(steps)
    if not {"test", "edit"}.isdisjoint(actions) and type(unconfirmed) is not bool:
        raise InvalidSteps("whether the source is unconfirmed is not said")
    if "edit" in actions and unconfirmed:
        raise InvalidSteps("settings that nobody has confirmed are changed directly")
    first = ACTIONS[actions[0]]
    needs = _person(actions, channel, unconfirmed is True)
    return Plan(filled, first.performer, needs, first.source)


def needs_person_again(steps: object, *, channel: str, stored: bool) -> bool:
    """Whether a person confirms a stored request, worked out from its steps and its channel. A
    performer compares it with ``needs_person`` of the row before it starts. For a ``test`` alone
    over MCP the answer depended on the source, so it is the stored one, and the performer looks at
    the source. :class:`InvalidSteps` when the steps are none that a request may hold."""
    if channel not in CHANNELS:
        raise InvalidSteps("the channel is not known")
    return _person(_checked(steps)[1], channel, stored)
