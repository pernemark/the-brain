"""No connector text in errors, logs or representations (M06-1 criterion 13, M06-2 criterion 13).

Synthetic: every name, key, space key, content id and base-URL path holds a unique canary
``CONF-CANARY-<n>``; hosts are under ``example.org``.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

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


# M06-2 criterion 13: the connector's sync, fetch and permission reads ---------------------------

SPACE = "CANARYSPACE77"  # space keys hold letters and digits only; this one is unique
# Content ids are digits only. The canary is a 15-digit run that no counter, clock or thread id
# reaches by chance, and numeric LogRecord fields are left out of the scan (they are not text).
ID_TAG = "98765432123"
IDS = (f"{ID_TAG}0001", f"{ID_TAG}0002", f"{ID_TAG}0003", f"att{ID_TAG}0004")


def _leak_site() -> tuple[Any, Any]:
    from brain.connectors.confluence.access_reads import SpaceGrants
    from tests.connectors.confluence.server import (
        FakeSite,
        Reads,
        attachment,
        blog,
        grants,
        page,
        restriction,
        space_body,
    )

    root = page(IDS[0], SPACE, title="CONF-CANARY-200 root")
    child = page(
        IDS[1],
        SPACE,
        title="CONF-CANARY-201 child",
        ancestors=[{k: root[k] for k in ("id", "type", "status", "title")}],
    )
    post = blog(IDS[2], SPACE)
    att = attachment(IDS[3], child, name="CONF-CANARY-202 file.txt")
    groups = ["conf-canary-203 team", "conf-canary-204 staff"]
    site = FakeSite(
        spaces={SPACE: space_body(SPACE, name="CONF-CANARY-205 space")},
        contents=[root, child, post, att],
        restrictions={IDS[1]: restriction(users=["CONF-CANARY-206-u1"], groups=[groups[0]])},
        groups={
            groups[0]: ["CONF-CANARY-206-u1", "CONF-CANARY-207-u2"],
            groups[1]: ["CONF-CANARY-206-u1"],
        },
    )
    space_grants = grants(users=["CONF-CANARY-208-u3"], groups=[groups[1]], complete=False)
    reads = Reads(
        spaces={SPACE: SpaceGrants(space_grants, False, NOW_)},
        active={"CONF-CANARY-206-u1": True},
    )
    return site, reads


NOW_ = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
BASE_LEAKS = [
    "CONF-CANARY",
    "conf-canary",
    SPACE,
    ID_TAG,
    "wiki.example.test",
    "/rest/api",
    "elsewhere",
]


def _clean_records(records: list[logging.LogRecord], leaks: list[str]) -> None:
    for record in records:
        texts = [record.getMessage(), repr(record.args), repr(getattr(record, "fields", ""))]
        if record.exc_info:
            texts.append(logging.Formatter().formatException(record.exc_info))
        texts.append(
            repr({k: v for k, v in record.__dict__.items() if not isinstance(v, int | float)})
        )
        for text in texts:
            for tag in leaks:
                assert tag.lower() not in text.lower(), record.getMessage()
        if record.getMessage() == "confluence permissions":
            reasons = dict(record.fields["reasons"])  # type: ignore[attr-defined]
            assert set(reasons) <= REASONS


@pytest.mark.anyio
async def test_canaries_never_appear_in_sync(caplog: pytest.LogCaptureFixture) -> None:
    from brain.connectors.confluence.client import Client
    from brain.connectors.confluence.config import parse_config
    from brain.core.connector_api import ItemRef
    from tests.connectors.confluence import test_errors
    from tests.connectors.confluence.server import TOKEN, connector, serve, source

    leaks = [*BASE_LEAKS, TOKEN]
    site, reads = _leak_site()
    caplog.set_level(logging.DEBUG)
    transport = serve(site)
    given = source(transport, SPACE)
    checked = connector(reads)
    found = await checked.discover(given)
    batch = await checked.changes(given, None)
    assert len(found.items) == len(batch.changes) == 4
    for entry in found.items:
        fetched = await checked.fetch(given, entry.ref)
        evidence = await checked.permissions(given, entry.ref)
        assert_repr_clean(evidence, leaks)
        assert fetched.content
    raised = 0
    for ident in (*IDS, f"{ID_TAG}0009"):
        try:
            await connector().permissions(given, ItemRef(ident, "x"))
        except ConnectorError as error:
            assert_clean(error, leaks)
            raised += 1
    assert raised == 5
    config = parse_config(given.config)
    client = Client(given, config, "fetch", clock=lambda: NOW_, sleep=asyncio.sleep)
    for value in (checked, config, client, reads.spaces[SPACE]):
        assert_repr_clean(value, leaks)
    # every failure of every method, with canaries in the body and headers
    for target in test_errors.TARGETS:
        for answer in test_errors.ANSWERS.values():
            faults, extra = answer(test_errors.TARGETS[target])
            try:
                await test_errors._call(target, test_errors._site(), faults, extra)
            except ConnectorError as error:
                assert_clean(error, leaks)
    _clean_records(caplog.records, leaks)
    assert any(r.getMessage() == "confluence permissions" for r in caplog.records)
    assert any(r.getMessage() == "confluence answered" for r in caplog.records)
