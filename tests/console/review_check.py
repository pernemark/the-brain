"""The key ``review`` of an answer (``docs/work/M13-28.md`` decision 3) as a check.

``review(value)`` gives what is wrong with it, in words, or an empty list. It stands alone, since
the contract of the requests of M13-18 gives the same value and calls it too.
"""

from __future__ import annotations

from typing import Any

USES = ("read", "link")
SCHEMES = ("http", "https", "smb", "file")
CREDENTIAL_USES = ("own", "approved", "changed", "first", "known", "new")
ACCESS = (
    "all_public",
    "anonymous_public",
    "share_access",
    "principal_host",
    "unknown_type",
)
STATES = ("draft", "on", "off", "removed")
MOST = {"addresses": 500, "credentials": 64, "used_by": 5, "places": 5}
MAX_WRITTEN = 2_048
MAX_NAME = 200

_ORIGIN = {"scheme", "host", "port", "subdomains"}
_ADDRESS = {*_ORIGIN, "use", "understood", "path", "written", "written_cut", "where", "count"}
_USER = {"id", "name", "name_cut", "state", "current", "addresses", "addresses_more"}


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _keys(value: Any, keys: set[str], where: str) -> list[str]:
    if type(value) is not dict:
        return [f"{where} is not an object"]
    return [] if set(value) == keys else [f"{where} has other keys: {set(value) ^ keys}"]


def _cut(text: Any, cut: Any, most: int, where: str) -> list[str]:
    fine = type(text) is str and type(cut) is bool and len(text) <= most
    return [] if fine and (not cut or len(text) == most) else [f"{where} is not a text or too long"]


def _origin(value: dict[str, Any], where: str) -> list[str]:
    scheme, host, port = value["scheme"], value["host"], value["port"]
    fine = (
        (scheme is None or scheme in SCHEMES)
        and (host is None or (type(host) is str and host != ""))
        and (port is None or (type(port) is int and 1 <= port <= 65_535))
        and type(value["subdomains"]) is bool
        and (host is not None or port is None)
        and (host is not None or scheme in (None, "file"))
    )
    return [] if fine else [f"{where} is not a place"]


def _address(value: Any, where: str) -> list[str]:
    found = _keys(value, _ADDRESS, where)
    if found:
        return found
    found = _origin(value, where) + _cut(value["written"], value["written_cut"], MAX_WRITTEN, where)
    if value["use"] not in USES or type(value["understood"]) is not bool:
        found.append(f"{where} has an unknown use")
    if type(value["where"]) is not str or not value["where"].startswith("settings."):
        found.append(f"{where} does not say where it stands")
    if not _count(value["count"]) or not value["count"]:
        found.append(f"{where}.count is not a number of places")
    if type(value["path"]) not in (str, type(None)):
        found.append(f"{where}.path is not a text")
    place = (value["scheme"], value["host"], value["port"], value["path"])
    if value["understood"] == (place == (None,) * 4):
        found.append(f"{where}.understood does not fit its place")
    if value["path"] is not None and value["scheme"] not in ("smb", "file"):
        found.append(f"{where}.path is given for a URL")
    return found


def _user(value: Any, where: str) -> list[str]:
    found = _keys(value, _USER, where)
    if found:
        return found
    found = _cut(value["name"], value["name_cut"], MAX_NAME, f"{where}.name")
    if type(value["id"]) is not str:
        found.append(f"{where}.id is not a text")
    if value["state"] not in STATES or type(value["current"]) not in (bool, type(None)):
        found.append(f"{where} has an unknown state")
    if value["state"] == "removed" and value["current"] is not False:
        found.append(f"{where}.current is given for a removed source")
    places = value["addresses"]
    if type(places) is not list:
        return [*found, f"{where}.addresses is not a list"]
    if len(places) > MOST["places"] or not _count(value["addresses_more"]):
        found.append(f"{where}.addresses are too many")
    if places and value["current"] is not True:
        found.append(f"{where}.addresses are given without a look")
    for at, place in enumerate(places):
        wrong = _keys(place, _ORIGIN, f"{where}.addresses[{at}]")
        found += wrong or _origin(place, f"{where}.addresses[{at}]")
    return found


def _credential(value: Any, where: str) -> list[str]:
    found = _keys(value, {"name", "use", "used_by", "more"}, where)
    if found:
        return found
    use, users, more = value["use"], value["used_by"], value["more"]
    if type(value["name"]) is not str or use not in CREDENTIAL_USES:
        return [f"{where}.use is not one of its values"]
    if type(users) is not list or not _count(more):
        return [f"{where}.used_by is not a list, or its rest is no number"]
    if value["name"].startswith("ui."):
        found.append(f"{where} shows a stored name")
    if use == "own" and not value["name"].startswith("console:"):
        found.append(f"{where} is a mounted file that no source owns")
    if use in ("own", "first") and (users or more):
        found.append(f"{where} has other users")
    if use == "known" and not users:
        found.append(f"{where} is known by nobody")
    if len(users) > MOST["used_by"]:
        found.append(f"{where}.used_by are too many")
    if more and len(users) != MOST["used_by"]:
        found.append(f"{where}.more is given beside a short list")
    for at, user in enumerate(users):
        found += _user(user, f"{where}.used_by[{at}]")
    return found


def review(value: Any) -> list[str]:
    """What is wrong with this ``review``, or an empty list."""
    keys = {"addresses", "more", "access", "credentials", "credentials_more"}
    found = _keys(value, keys, "review")
    if found:
        return found
    addresses, credentials = value["addresses"], value["credentials"]
    if any(type(value[key]) is not list for key in ("addresses", "access", "credentials")):
        return ["review has something else than a list"]
    for name, left, listed in (
        ("addresses", value["more"], addresses),
        ("credentials", value["credentials_more"], credentials),
    ):
        if len(listed) > MOST[name] or not _count(left):
            found.append(f"review.{name} are too many")
        elif left and len(listed) != MOST[name]:
            found.append(f"review.{name} are short, and some are left out")
    for at, address in enumerate(addresses):
        found += _address(address, f"review.addresses[{at}]")
    for at, credential in enumerate(credentials):
        found += _credential(credential, f"review.credentials[{at}]")
    for at, entry in enumerate(value["access"]):
        wrong = _keys(entry, {"code", "where"}, f"review.access[{at}]")
        if not wrong and entry["code"] not in ACCESS:
            wrong = [f"review.access[{at}] has an unknown code"]
        elif not wrong and type(entry["where"]) not in (str, type(None)):
            wrong = [f"review.access[{at}].where is not a text"]
        found += wrong
    if found:
        return found
    ranks = [(each["understood"], each["use"] == "link") for each in addresses]
    if ranks != sorted(ranks, key=lambda rank: (rank[0], rank[0] and rank[1])):
        found.append("review.addresses are not in their order")
    names = [each["name"] for each in credentials]
    if names != sorted(set(names)):
        found.append("review.credentials are not by name")
    return found
