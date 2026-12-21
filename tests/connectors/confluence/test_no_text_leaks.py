"""No connector text in errors or representations (M06-1 criterion 13).

Synthetic: every name, key, space key, content id and base-URL path holds a unique canary
``CONF-CANARY-<n>``; hosts are under ``example.org``.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from brain.connectors.confluence import (
    REASONS,
    AccessInput,
    instance_key,
    map_access,
    parse_restrictions,
    with_user_states,
)
from brain.core.connector_api import ConnectorError, InvalidValue
from tests.connectors.confluence.builders import (
    access,
    grants,
    membership,
    node,
    site,
    space,
    state,
    user,
)
from tests.connectors.confluence.cases import all_raising

_counter = itertools.count()


def canary() -> str:
    return f"CONF-CANARY-{next(_counter)}"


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


def assert_clean(error: BaseException, tags: list[str]) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    for current in _chain(error):
        texts = [str(current), repr(current), *map(str, current.args)]
        texts += [str(note) for note in getattr(current, "__notes__", [])]
        for text in texts:
            for tag in tags:
                assert tag.lower() not in text.lower()


def assert_repr_clean(value: object, tags: list[str]) -> None:
    for text in (repr(value), str(value)):
        for tag in tags:
            assert tag.lower() not in text.lower(), text


def _models(value: AccessInput) -> list[object]:
    found: list[object] = [value, value.space, value.space.grants, value.site, value.content]
    found += [*value.space.grants.users, *value.ancestors, *value.memberships, *value.user_states]
    if value.container is not None:
        found.append(value.container)
    for item in (value.content, value.container, *value.ancestors):
        if item is not None:
            found.append(item.restriction)
    return found


def test_canaries_never_appear() -> None:
    tags: list[str] = []
    # Inputs that raise (criteria 2, 3 and 7).
    for _ in range(3):
        tag = canary()
        tags.append(tag)
        for label, value, expected in all_raising(tag):
            with pytest.raises(expected) as caught:
                map_access(value)  # type: ignore[arg-type]
            assert_clean(caught.value, [tag])
            if type(value).__module__.startswith("brain.connectors.confluence"):
                assert_repr_clean(value, [tag])
            del label
    # Inputs that return (criteria 4, 6, 9 to 12, 14).
    tag = canary()
    tags.append(tag)
    instance = instance_key(f"https://wiki.example.org/{tag}")
    lower = tag.lower()
    returning = [
        access(
            node(
                f"c{tag}",
                grants([f"u{tag}", user(None)], [f"g{lower}"], complete=False),
                space_key=f"S{tag}",
            ),
            ancestors=[node(f"a{tag}", grants([f"u{tag}"], [f"h{lower}"]), space_key=f"S{tag}")],
            space_value=space(
                grants([user(f"v{tag}", None)], [f"g{lower}", f"h{lower}"]),
                key=f"S{tag}",
                anonymous=True,
            ),
            site_value=site(None),
            memberships=[membership(f"h{lower}", [f"u{tag}", f"w{tag}"], complete=False)],
            user_states=[state(f"w{tag}")],
            instance=instance,
        ),
        access(
            node(f"c{tag}", kind="attachment", space_key=f"S{tag}"),
            container=node(f"k{tag}", space_key=f"S{tag}"),
            space_value=space(grants([f"u{tag}"], [f"g{lower}"]), key=f"S{tag}", anonymous=True),
            site_value=site(True),
            instance=instance,
        ),
    ]
    for value in returning:
        result = map_access(value)
        assert_repr_clean(result, [tag])
        assert_repr_clean(result.evidence, [tag])
        for reason, count in result.reasons:
            assert reason in REASONS
            assert_repr_clean((reason, count), [tag])
        for model in _models(value):
            assert_repr_clean(model, [tag])
    # The parser, the state helper and the instance key.
    tag = canary()
    tags.append(tag)
    bad_payloads: list[object] = [
        {f"op{tag}": {}},
        {"read": {"restrictions": {"user": {"results": [tag]}, "group": {"results": []}}}},
        {"read": {"operation": tag, "restrictions": {}}},
        {"update": {tag: tag}},
        tag,
    ]
    for payload in bad_payloads:
        with pytest.raises(ConnectorError) as raised:
            parse_restrictions(payload)
        assert_clean(raised.value, [tag])
    with pytest.raises(ConnectorError) as raised:
        with_user_states(grants([f"u{tag}"]), [state(f"u{tag}", "yes")])  # type: ignore[arg-type]
    assert_clean(raised.value, [tag])
    for url in (
        f"https://{tag}@wiki.example.org/",
        f"https://wiki.example.org/{tag}?x={tag}",
        f"ftp://wiki.example.org/{tag}",
        f"https://wiki.example.org/{tag}#{tag}",
        f"https://wiki.example.org/{tag * 12}",
        f"https://wiki.example.org:{tag}/",
    ):
        with pytest.raises(InvalidValue) as refused:
            instance_key(url)
        assert_clean(refused.value, [tag])
    assert len(tags) == 5
