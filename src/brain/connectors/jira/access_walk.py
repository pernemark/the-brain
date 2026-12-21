"""Collects the checked parts of a Jira permission input (M06-5 criterion 2). Pure.

A :class:`Walk` checks user references, holder listings and people (role actors, custom field
values) with exact types, and collects each read time and each user state it meets, so the mapping
can take the oldest read time (decision 13) and a user's state from every part that states it. A
by-username reference is never read as a key (decision 8): it checks, then counts as unresolved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jira.access_model import Grants, Holder, Nobody, UserRef
from brain.connectors.jira.value_check import (
    Quiet,
    flag,
    folded,
    items,
    of_type,
    optional_flag,
    optional_text,
    text,
    unknown,
    utc_time,
)

# A person slot (lead, reporter, assignee): ("unknown", None), ("nobody", None) or ("user", key),
# the key None when the reference could not be resolved to a user key.
Slot = tuple[str, str | None]


@dataclass(frozen=True, repr=False)
class CheckedHolder(Quiet):
    type: str
    parameter: str | None
    user: Slot


@dataclass(frozen=True, repr=False)
class Listing:
    holders: tuple[CheckedHolder, ...]
    complete: bool

    def __repr__(self) -> str:
        return f"<Listing {len(self.holders)} holders>"


@dataclass(frozen=True, repr=False)
class People:
    """Users (key or None when unresolved), folded groups, and unrecognised entries."""

    users: tuple[str | None, ...]
    groups: frozenset[str]
    unrecognised: int = 0

    def __repr__(self) -> str:
        return f"<People {len(self.users)} users {len(self.groups)} groups>"


class Walk:
    """Collects read times and user states while the input is checked."""

    def __init__(self) -> None:
        self.times: list[datetime] = []
        self.states: dict[str, list[bool]] = {}

    def moment(self, value: object) -> None:
        self.times.append(utc_time(value))

    def ref(self, value: object) -> str | None:
        ref = of_type(value, UserRef)
        by = text(ref.by)
        if by not in ("key", "name"):
            raise unknown("a user reference has an unknown kind")
        raw = optional_text(ref.value)
        active = optional_flag(ref.active)
        if ref.read_at is not None:
            self.moment(ref.read_at)
        if by != "key" or raw is None:
            return None  # a username is never read as a key (decision 8)
        if active is not None:
            self.states.setdefault(raw, []).append(active)
        return raw

    def slot(self, value: object, *, nobody: bool) -> Slot:
        if value is None:
            return ("unknown", None)
        if nobody and type(value) is Nobody:
            return ("nobody", None)
        return ("user", self.ref(value))

    def people(self, users: object, groups: object, unrecognised: object = 0) -> People:
        if type(unrecognised) is not int or unrecognised < 0:
            raise unknown("an unrecognised-entry count of the permission input is not a count")
        keys = tuple(self.ref(user) for user in items(users))
        return People(keys, frozenset(folded(name) for name in items(groups)), unrecognised)

    def listing(self, value: object) -> Listing:
        grants = of_type(value, Grants)
        holders = []
        for raw in items(grants.holders):
            holder = of_type(raw, Holder)
            kind = text(holder.type)
            parameter = optional_text(holder.parameter)
            if kind == "group" and parameter is not None:
                parameter = folded(parameter)
            user = self.slot(holder.user, nobody=False)
            holders.append(CheckedHolder(kind, parameter, user))
        self.moment(grants.read_at)
        return Listing(tuple(holders), flag(grants.complete))
