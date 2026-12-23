"""The canaries of the search leak suite, and how an answer is searched for them (M08-7
decision 7). SYNTHETIC text only.

A canary is at least 15 characters long, has letters from outside hexadecimal (so it is never part
of an id, a digest or a time), is unique in the session, and is never part of another one: its
number has a fixed width and is closed by letters. The words the suite searches for are in none.
"""

from __future__ import annotations

import dataclasses
import itertools
import string
from collections.abc import Iterable, Sequence
from typing import Any
from uuid import UUID

from tests.permissions.leak.harness import serialise

# The words searched for, and the filler of the synthetic texts.
WORD = "zebra"
_NUMBERS = itertools.count(1)
_ISSUED: list[str] = []
_OUTSIDE_HEX = frozenset(set(string.ascii_letters) - set("abcdefABCDEF"))


def canary(role: str) -> str:
    """A canary not issued before in this session; ``role`` is a word of letters."""
    made = f"LeakQZ-{role}-{next(_NUMBERS):06d}-QZend"
    _ISSUED.append(made)
    return made


def issued() -> tuple[str, ...]:
    return tuple(_ISSUED)


def problems(values: Sequence[str]) -> list[str]:
    """Every breach of the rules above among ``values``."""
    found = [f"short: {value}" for value in values if len(value) < 15]
    found += [
        f"could be hexadecimal: {value}"
        for value in values
        if sum(char in _OUTSIDE_HEX for char in value) < 3
    ]
    found += [f"holds the searched word: {value}" for value in values if WORD in value.lower()]
    if len(set(values)) != len(values):
        found.append("not unique")
    for one, other in itertools.permutations(set(values), 2):
        if one in other:
            found.append(f"{one} is part of {other}")
    return found


def id_forms(value: UUID) -> tuple[str, str, str]:
    return str(value), str(value).upper(), value.hex


def leaks(text: str, marks: Iterable[str], ids: Iterable[UUID] = ()) -> list[str]:
    """The canaries, in any case, and the ids, in any form, that ``text`` holds."""
    folded = text.lower()
    found = [mark for mark in marks if mark.lower() in folded]
    return found + [str(value) for value in ids if any(form in text for form in id_forms(value))]


def _reprs(value: Any) -> Iterable[str]:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        yield repr(value)
        for one in dataclasses.fields(value):
            yield from _reprs(getattr(value, one.name))
    elif isinstance(value, tuple):
        for item in value:
            yield from _reprs(item)


def everything(value: Any) -> str:
    """Every field of ``value`` as JSON, and every ``repr`` that can be reached from it."""
    return "\n".join([serialise(value), *_reprs(value)])
