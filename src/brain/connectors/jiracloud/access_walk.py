"""Collects the checked parts of a Jira Cloud permission input (M06-11). Pure.

A :class:`Walk` checks user references, holder listings and people (role actors, custom field
values) with exact types, and collects each read time and everything a part states about an
account, so the mapping takes the oldest read time and judges an account from every part.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jiracloud.access_model import Grants, Holder, Nobody, UserRef
from brain.connectors.jiracloud.value_check import (
    Quiet,
    flag,
    items,
    of_type,
    optional_flag,
    optional_text,
    text,
    unknown,
    usable,
    utc_time,
)

# A person slot (lead, reporter, assignee): ("unknown", None), ("nobody", None) or ("user", id),
# the id None when the reference names no account.
Slot = tuple[str, str | None]
# What one part states about an account: its ``active`` flag and ``accountType``.
State = tuple[bool | None, str | None]


@dataclass(frozen=True, repr=False)
class CheckedHolder(Quiet):
    type: str
    value: str | None
    user: Slot
    unusable: bool


@dataclass(frozen=True, repr=False)
class Listing:
    holders: tuple[CheckedHolder, ...]
    complete: bool

    def __repr__(self) -> str:
        return f"<Listing {len(self.holders)} holders>"


@dataclass(frozen=True, repr=False)
class People:
    """Account ids (None when unresolved), group ids, and unrecognised entries."""

    users: tuple[str | None, ...]
    groups: frozenset[str]
    unrecognised: int = 0

    def __repr__(self) -> str:
        return f"<People {len(self.users)} users {len(self.groups)} groups>"


class Walk:
    """Collects read times and account states while the input is checked."""

    def __init__(self) -> None:
        self.times: list[datetime] = []
        self.states: dict[str, list[State]] = {}

    def moment(self, value: object) -> None:
        self.times.append(utc_time(value))

    def state(self, account_id: str, active: object, account_type: object) -> None:
        found = (optional_flag(active), optional_text(account_type))
        self.states.setdefault(account_id, []).append(found)

    def ref(self, value: object) -> str | None:
        ref = of_type(value, UserRef)
        ident = optional_text(ref.value)
        active = optional_flag(ref.active)
        account_type = optional_text(ref.account_type)
        if ref.read_at is not None:
            self.moment(ref.read_at)
        if ident is None or not usable(ident):
            return None
        self.state(ident, active, account_type)
        return ident

    def slot(self, value: object, *, nobody: bool) -> Slot:
        if value is None:
            return ("unknown", None)
        if nobody and type(value) is Nobody:
            return ("nobody", None)
        return ("user", self.ref(value))

    def groups(self, value: object) -> tuple[frozenset[str], int]:
        """The usable group ids of ``value``, and how many entries name no group."""
        ids = [text(ident) for ident in items(value)]
        found = frozenset(ident for ident in ids if usable(ident))
        return found, sum(not usable(ident) for ident in ids)

    def people(self, users: object, groups: object, unrecognised: object = 0) -> People:
        if type(unrecognised) is not int or unrecognised < 0:
            raise unknown("an unrecognised-entry count of the permission input is not a count")
        keys = tuple(self.ref(user) for user in items(users))
        found, unnamed = self.groups(groups)
        return People(keys, found, unrecognised + unnamed)

    def listing(self, value: object) -> Listing:
        grants = of_type(value, Grants)
        holders = []
        for raw in items(grants.holders):
            holder = of_type(raw, Holder)
            user = self.slot(holder.user, nobody=False)
            checked = CheckedHolder(
                text(holder.type), optional_text(holder.value), user, flag(holder.unusable)
            )
            holders.append(checked)
        self.moment(grants.read_at)
        return Listing(tuple(holders), flag(grants.complete))
