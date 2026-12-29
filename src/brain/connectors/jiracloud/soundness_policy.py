"""Which principals are sound for the levels of one item (M06-11). Pure: no I/O.

A principal is emitted only when every holder of it satisfies every level. An account is emitted
only when every part that states something about it allows it: known to be ``active``, with
``accountType`` ``atlassian``, and nowhere said to be inactive, an app or a customer.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable

from brain.connectors.jiracloud.access_check import Checked
from brain.connectors.jiracloud.holder_policy import (
    ID_UNREPRESENTABLE,
    LISTING_INCOMPLETE,
    MEMBERSHIP_UNKNOWN,
    USER_STATE_UNKNOWN,
    Members,
)
from brain.connectors.jiracloud.principal_policy import (
    app_principal,
    authenticated_principal,
    group_principal,
    user_principal,
)
from brain.core.connector_api import Principal

ACCOUNT_PERSON = "atlassian"
# Account types that are known and are never a person: dropping them is exact.
ACCOUNT_OTHERS = ("app", "customer")


def _person(given: Checked, ident: str) -> bool | None:
    """True for a known active person, False for a known other or inactive one, else None."""
    seen = given.states.get(ident, [])
    actives = {active for active, _ in seen}
    types = {kind for _, kind in seen if kind is not None}
    if False in actives or types & set(ACCOUNT_OTHERS):
        return False
    return True if True in actives and types == {ACCOUNT_PERSON} else None


def _user_ok(given: Checked, ident: str, level: Members) -> bool:
    if level.everyone or ident in level.users:
        return True
    listings = given.memberships
    return any(group in listings and ident in listings[group][0] for group in level.groups)


def _emit(
    built: Principal | None, emitted: set[Principal], reasons: Counter[str]
) -> Principal | None:
    if built is None:
        reasons[ID_UNREPRESENTABLE] += 1
    else:
        emitted.add(built)
    return built


def sound(levels: list[Members], test: Callable[[Members], bool]) -> bool:
    return all(test(level) for level in levels)


def _app_ok(app: str) -> Callable[[Members], bool]:
    return lambda level: level.everyone or app in level.apps


def group_ok(group: str) -> Callable[[Members], bool]:
    return lambda level: level.everyone or group in level.groups


def _principals(given: Checked, levels: list[Members], reasons: Counter[str]) -> set[Principal]:
    emitted: set[Principal] = set()
    apps = set().union(*(level.apps for level in levels))
    for app in sorted(apps):
        if sound(levels, _app_ok(app)):
            _emit(app_principal(given.instance, app), emitted, reasons)
        else:
            reasons[MEMBERSHIP_UNKNOWN] += 1  # who holds the application is not read
    covered: set[str] = set()
    for group in sorted(set().union(*(level.groups for level in levels))):
        listing = given.memberships.get(group)
        if sound(levels, group_ok(group)):
            if _emit(group_principal(given.instance, group), emitted, reasons) and listing:
                covered |= listing[0]
        elif listing is None:
            reasons[MEMBERSHIP_UNKNOWN] += 1
        elif not listing[1]:
            reasons[LISTING_INCOMPLETE] += 1
    candidates = set().union(*(level.users for level in levels))
    candidates |= set().union(*(members for members, _ in given.memberships.values()))
    for key in sorted(candidates - covered):
        if not all(_user_ok(given, key, level) for level in levels):
            continue
        state = _person(given, key)
        if state is None:
            reasons[USER_STATE_UNKNOWN] += 1
        elif state:
            _emit(user_principal(given.instance, key), emitted, reasons)
    return emitted


def sound_principals(
    given: Checked, levels: list[Members], reasons: Counter[str]
) -> set[Principal]:
    if sound(levels, lambda m: m.everyone):
        emitted: set[Principal] = set()
        _emit(authenticated_principal(given.instance), emitted, reasons)
        return emitted
    return _principals(given, levels, reasons)
