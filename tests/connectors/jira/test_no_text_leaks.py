"""No connector text in errors or representations (M06-5 criterion 14).

Synthetic: every name, key, role name, field id, project id, issue id, comment id and base-URL path
holds a unique canary ``JIRA-CANARY-<n>``; hosts are under ``example.test``.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
from collections.abc import Iterator

import pytest
from tests.connectors.jira.builders import lookup
from tests.connectors.jira.cases import payloads, raising, returning

from brain.connectors.jira import (
    REASONS,
    Holder,
    UserRef,
    instance_key,
    map_access,
    parse_browse_grants,
    parse_comment_visibility,
    parse_role_actors,
    with_users,
)
from brain.core.connector_api import ConnectorError, InvalidValue

_counter = itertools.count()
PARSERS = {
    "scheme": parse_browse_grants,
    "role": parse_role_actors,
    "comment": parse_comment_visibility,
}


def canary() -> str:
    return f"JIRA-CANARY-{next(_counter)}"


def _chain(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    todo: list[BaseException | None] = [error]
    while todo:
        current = todo.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        todo += [current.__cause__, current.__context__]


def assert_clean(error: BaseException, tag: str) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    for current in _chain(error):
        texts = [str(current), repr(current), *map(str, current.args), *map(repr, current.args)]
        texts += [str(note) for note in getattr(current, "__notes__", [])]
        for text in texts:
            assert tag.lower() not in text.lower(), text


def assert_repr_clean(value: object, tag: str) -> None:
    for text in (repr(value), str(value)):
        assert tag.lower() not in text.lower(), text


# A model's repr names its class and at most counts: "<Grants 3 holders>", never a field's text.
COUNTS_ONLY = re.compile(r"<[A-Z][A-Za-z]+(?: [0-9?]+ [a-z]+)*>")


def assert_counts_only(value: object, tag: str) -> None:
    assert_repr_clean(value, tag)
    assert COUNTS_ONLY.fullmatch(repr(value)), repr(value)
    assert COUNTS_ONLY.fullmatch(str(value)), str(value)


def _models(value: object) -> Iterator[object]:
    """Every model value of the package reachable from ``value``."""
    if type(value) is tuple or type(value) is list:
        for item in value:
            yield from _models(item)
    elif dataclasses.is_dataclass(value) and type(value).__module__.startswith("brain.connectors"):
        yield value
        for field in dataclasses.fields(value):
            yield from _models(getattr(value, field.name))


def test_canaries_never_appear() -> None:
    seen = 0
    # Inputs that raise (criteria 2, 3 and 8).
    tag = canary()
    for label, value in raising(tag):
        with pytest.raises(ConnectorError) as caught:
            map_access(value)  # type: ignore[arg-type]
        assert_clean(caught.value, tag)
        for model in _models(value):
            assert_counts_only(model, tag)
            seen += 1
        del label
    # Inputs that return (criteria 4 to 7, 11 to 13, 15).
    tag = canary()
    for label, value in returning(tag):
        result = map_access(value)  # type: ignore[arg-type]
        assert_repr_clean(result, tag)
        assert_repr_clean(result.evidence, tag)
        assert result.evidence.principals or label == "unknown everything"
        for reason, count in result.reasons:
            assert reason in REASONS
            assert type(count) is int
        for model in _models(value):
            assert_counts_only(model, tag)
            seen += 1
    assert seen > 200
    # The parsers, the username helper and the instance key.
    tag = canary()
    for label, case in payloads(tag):
        assert type(case) is list
        parser, payload = str(case[0]), case[1]
        with pytest.raises(ConnectorError) as raised:
            PARSERS[parser](payload)
        assert_clean(raised.value, tag)
        del label
    parsed = parse_browse_grants(
        {
            "permissions": [
                {"holder": {"type": "user", "user": {"name": tag}}, "permission": "BROWSE_PROJECTS"}
            ]
        }
    )
    assert_repr_clean(parsed, tag)
    resolved = with_users(parsed, [lookup(tag, f"k{tag}")])
    assert_repr_clean(resolved, tag)
    for model in _models(resolved):
        assert_counts_only(model, tag)
    wrong_key: object = 5
    for bad in ([lookup(tag, f"k{tag}")] * 2, [lookup(tag, wrong_key)], [tag]):  # type: ignore[arg-type]
        with pytest.raises(ConnectorError) as raised:
            with_users(parsed, bad)  # type: ignore[arg-type]
        assert_clean(raised.value, tag)
    with pytest.raises(ConnectorError) as raised:
        with_users((Holder("user", None, UserRef("name", tag)), tag), [])  # type: ignore[arg-type]
    assert_clean(raised.value, tag)
    for url in (
        f"https://{tag}@jira.example.test/",
        f"https://jira.example.test/{tag}?x={tag}",
        f"ftp://jira.example.test/{tag}",
        f"https://jira.example.test/{tag}#{tag}",
        f"https://jira.example.test/{tag * 12}",
        f"https://jira.example.test:{tag}/",
        f"https://{tag}.example.test/a b",
    ):
        with pytest.raises(InvalidValue) as refused:
            instance_key(url)
        assert_clean(refused.value, tag)
