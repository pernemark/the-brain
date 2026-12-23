"""The length of a key path and the memory of the walks over a definition (``docs/work/M13-7.md``
decision 11, criterion 10). Synthetic data only."""

from __future__ import annotations

import json
import tracemalloc
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest

from brain.operations import onboard_calc
from brain.operations.console_body_policy import MAX_BYTES
from brain.operations.console_settings_policy import stored_settings
from brain.operations.onboard_checks import validate
from brain.operations.onboard_definition import MAX_KEY_PATH, Definition, check_shape
from brain.operations.onboard_source import INVALID, Refused
from tests.operations.console_write_support import Bench
from tests.operations.onboard_support import Desk
from tests.operations.support import settings

TEXT = "a key path of `config` is longer than 512 characters: use shorter keys or less nesting"
ADDRESS = "https://canary@a.invalid"


def nested(length: int) -> dict[str, Any]:
    """A configuration whose one longest path, over 25 levels, has ``length`` characters."""
    value: Any = 1
    left = length - len("config")
    for level in range(25):
        size = left // (25 - level)
        value = {"k" * (size - 1): value}
        left -= size
    found: dict[str, Any] = value
    return found


CASES: dict[str, Callable[[int], dict[str, Any]]] = {
    "a long key": lambda length: {"k" * (length - 7): 1},
    "nesting": nested,
    "list places": lambda length: {"k" * (length - 7 - 4): [0] * 11},  # `[10]`
    "a key in a list": lambda length: {"a": [{"k" * (length - 7 - 1 - 3 - 1): 1}]},
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_a_path_of_512_characters_is_the_longest(case: Callable[[int], dict[str, Any]]) -> None:
    check_shape(Definition("wiki", "web", case(MAX_KEY_PATH)))
    with pytest.raises(Refused) as info:
        check_shape(Definition("wiki", "web", case(MAX_KEY_PATH + 1)))
    assert (info.value.code, info.value.field, str(info.value)) == (INVALID, "config", TEXT)


@pytest.mark.anyio
async def test_the_command_and_both_requests_refuse_a_longer_one(desk: Desk) -> None:
    config = CASES["a long key"](513)
    for command in (("check",), ("add",)):
        assert await desk.refused(*command, desk.file("wiki", config)) == TEXT
    assert "digest" in await desk.ok("add", desk.file("wiki", CASES["a long key"](512)))
    assert await desk.refused("update", "wiki", desk.file("wiki", config)) == TEXT


@pytest.mark.anyio
async def test_the_console_refuses_a_longer_one(bench: Bench) -> None:
    config = CASES["a long key"](513)
    refusal = (422, "invalid", "settings")
    assert await bench.refused("POST", "", bench.definition("wiki", config)) == refusal
    source = await bench.add("wiki", CASES["a long key"](512))
    path = f"/{source['id']}"
    assert await bench.refused("PUT", path, bench.edit(source, config)) == refusal


# --- memory ---------------------------------------------------------------------------------------


def peak(walk: Callable[[], object]) -> int:
    """The bytes that ``walk`` held at most, its result included."""
    tracemalloc.start()
    try:
        kept = walk()
        found = tracemalloc.get_traced_memory()[1]
        del kept
        return found
    finally:
        tracemalloc.stop()


def test_the_measured_body_is_refused_before_any_path_is_kept() -> None:
    """65 000 characters over 12 500 references took 775 MiB in each of two walks."""
    config = {"k" * 65_000: [{"a_ref": "x"}] * 12_500}
    definition = Definition("wiki", "web", config)

    def refuse() -> None:
        for check in (check_shape, lambda each: validate(each, settings(), ["web"])):
            with pytest.raises(Refused, match="longer than 512"):
                check(definition)

    assert peak(refuse) < 4 * 2**20


def filled(member: str, letter: str, *, table: bool = False, tail: int) -> dict[str, Any]:
    """As many ``member`` as a body of 256 KiB holds under one key of ``letter``, so long that the
    longest path has 512 characters. ``tail``: the characters of a path after that key."""
    key = letter * (MAX_KEY_PATH - len("config.") - tail)
    room = MAX_BYTES - len(key.encode()) - 200
    size = len(member) + (len('"000000":') if table else 0) + 1
    count = room // size
    if table:
        text = ",".join(f'"{number:06}":{member}' for number in range(count))
        inner = "{" + text + "}"
    else:
        inner = "[" + ",".join([member] * count) + "]"
    raw = '{"' + key + '":' + inner + "}"
    assert MAX_BYTES * 0.98 < len(raw.encode()) <= MAX_BYTES
    found: dict[str, Any] = json.loads(raw)
    return found


SHAPES: dict[str, tuple[str, bool, int]] = {
    "references": ('{"a_ref":"x"}', False, len("[18000].a_ref")),
    "numbers": ("0", False, len("[130000]")),
    "texts": ('"x"', False, len("[65000]")),
    "an object of numbers": ("0", True, len(".000000")),
    "an object of texts": ('"x"', True, len(".000000")),
}


@pytest.mark.parametrize("letter", ["k", "\U0001f511"], ids=["ascii", "beyond the BMP"])
@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES)
def test_every_walk_over_an_accepted_body_stays_small(
    shape: tuple[str, bool, int], letter: str
) -> None:
    member, table, tail = shape
    config = filled(member, letter, table=table, tail=tail)
    definition = Definition("wiki", "web", config)
    check_shape(definition)
    source_id = uuid4()
    walks: dict[str, Callable[[], object]] = {
        "check_shape": lambda: check_shape(definition),
        "key_paths": lambda: onboard_calc.key_paths(config),
        "references": lambda: onboard_calc.references(config, source_id, None),
        "stored_settings": lambda: stored_settings(config, source_id),
        "validate": lambda: validate(definition, settings(), ["web"]),
    }
    took = {name: peak(walk) for name, walk in walks.items()}
    assert {name: size for name, size in took.items() if size >= 64 * 2**20} == {}
    assert peak(lambda: onboard_calc.credential_address(config)) < 4 * 2**20
    # An address in the last member is found, at its place.
    ((key, inner),) = config.items()
    if isinstance(inner, list):
        inner[-1] = ADDRESS
        where = f"config.{key}[{len(inner) - 1}]"
    else:
        last = list(inner)[-1]
        inner[last] = {"url": ADDRESS}
        where = f"config.{key}.{last}.url"
    assert onboard_calc.credential_address(config) == where
    assert peak(lambda: onboard_calc.credential_address(config)) < 4 * 2**20
