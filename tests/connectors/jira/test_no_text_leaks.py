"""No connector text in logs, errors or representations (M06-5 criterion 14, M06-6 criterion 13).

Synthetic: every name, key, role name, field id, project id, issue id, comment id and base-URL path
holds a unique canary ``JIRA-CANARY-<n>``; hosts are under ``example.test``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import logging
import re
from collections.abc import Iterator

import pytest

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
from brain.connectors.jira.access_policy import Needed
from brain.connectors.jira.checkpoint_policy import first_pass
from brain.connectors.jira.client import Client, Waits
from brain.connectors.jira.config import parse_config
from brain.connectors.jira.connector import UNDOCUMENTED, JiraConnector, platform_clock
from brain.connectors.jira.items import Built, comment_item, issue_item
from brain.connectors.jira.listing import Counted, checked_project
from brain.connectors.jira.paging_policy import offset_page
from brain.connectors.jira.reads_policy import project_read
from brain.connectors.jira.sync import Tally
from brain.core.connector_api import ConnectorError, InvalidValue, ItemRef
from brain.testing.fake_fetch import Exchange
from tests.connectors.jira.builders import lookup
from tests.connectors.jira.cases import payloads, raising, returning

from .server import (
    BASE_FIELDS,
    ISSUE_FIELDS,
    NOW,
    TOKEN,
    FakeSite,
    Reads,
    api,
    comment,
    connector,
    grant,
    issue,
    project,
    reply,
    search,
    serve,
    source,
    status,
)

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


# --- M06-6 criterion 13: the client, the sync and the permission reads ---------------------------

SYNC_REASONS = frozenset({"items", "skipped", "left_out", "comments_over_bound", "changes"})
SYNC_FIELDS = frozenset(
    {*SYNC_REASONS, "complete", "principals", "exact", "reasons", "requests", "status"}
)
KEY = "JCANARYKEY"  # a project key cannot hold a hyphen: its own canary


def _texts_of(records: list[logging.LogRecord]) -> list[str]:
    found = []
    for record in records:
        found += [record.getMessage(), repr(record.args), repr(getattr(record, "fields", None))]
        if record.exc_info and record.exc_info[1] is not None:
            found += [str(e) for e in _chain(record.exc_info[1])]
    return found


def _leaky_site() -> FakeSite:
    tag = "JIRA-CANARY-50"
    people = {
        "key": f"{tag}-key",
        "name": f"{tag}-name",
        "displayName": f"{tag}-display",
        "emailAddress": f"{tag}@example.test",
    }
    holders = [
        grant({"type": "group", "parameter": f"{tag}-group"}),
        grant({"type": "user", "parameter": f"{tag}-p", "user": {"name": f"{tag}-name"}}),
        grant({"type": "user", "parameter": f"{tag}-p", "user": {"key": f"{tag}-key"}}),
        grant({"type": "user", "parameter": f"{tag}-p", "user": {"name": f"{tag}-other"}}),
        grant({"type": "projectRole", "parameter": "10002"}),
        grant({"type": f"{tag}-type", "parameter": f"{tag}-param"}),
        grant({"type": "projectLead"}),
    ]
    vis = {"type": "role", "value": f"{tag}-role"}
    return FakeSite(
        projects=[project("10000", KEY, lead=people)],
        issues=[
            issue("20000", f"{KEY}-1", "10000", reporter=people, assignee=people),
            issue("20001", f"{KEY}-2", "10000", summary=7, description=f"{tag}-desc"),
        ],
        comments={"20000": [comment("30000", visibility=vis, author=people)]},
        grants={"10000": holders},
        roles={
            ("10000", "10002"): {
                "id": 10002,
                "name": f"{tag}-role",
                "actors": [
                    {"type": "atlassian-group-role-actor", "name": f"{tag}-actor-group"},
                    {"type": "atlassian-user-role-actor", "name": f"{tag}-actor-user"},
                ],
            }
        },
        role_list=[{"id": 10002, "name": f"{tag}-role"}],
        groups={f"{tag}-group".lower(): [people, {"name": f"{tag}-keyless"}]},
        users={f"{tag}-key": {**people, "active": True}},
        names={
            f"{tag}-name": {**people, "active": True},
            f"{tag}-other": {"name": "JIRA-CANARY-58", "key": "JIRA-CANARY-59", "active": True},
        },
    )


async def _calls(site: FakeSite, *extra: Exchange) -> list[object]:
    """Every contract call over the site: their results, or the errors they raised."""
    found: list[object] = []
    plugged = connector(Reads(anonymous=None))
    changes_jql = "project in (10000) ORDER BY updated ASC, key ASC"
    transport = serve(site, *extra, *search(changes_jql, site.issues))
    the_source = source(transport, KEY)
    refs = [
        ItemRef("project:10000", KEY),
        ItemRef("20000", f"{KEY}/{KEY}-1"),
        ItemRef("20001", f"{KEY}/{KEY}-2"),
        ItemRef("comment:30000", f"{KEY}/{KEY}-1/comment-30000"),
        ItemRef("JIRA-CANARY-51", f"{KEY}/JIRA-CANARY-52"),
        ItemRef("comment:30000", f"{KEY}/JIRA-CANARY-53/comment-30000"),
    ]
    attempts = [plugged.discover(the_source), plugged.changes(the_source, None)]
    attempts += [plugged.fetch(the_source, ref) for ref in refs]
    attempts += [plugged.permissions(the_source, ref) for ref in refs]
    for attempt in attempts:
        try:
            found.append(await attempt)
        except ConnectorError as error:
            found.append(error)
    return found


async def _package_values(site: FakeSite) -> list[object]:
    """The connector, the config, the client and the package's values made from the site."""
    the_source = source(serve(site), KEY)
    config = parse_config(the_source.config)
    waits = Waits(platform_clock, asyncio.sleep)
    client = Client(the_source, config, "discover", waits, 10)
    info = checked_project(site.projects[0], KEY)
    assert info is not None
    built = issue_item(info, site.issues[0])
    assert isinstance(built, Built)
    skip = issue_item(info, site.issues[1])
    found: list[object] = [connector(), JiraConnector(UNDOCUMENTED, platform_clock), UNDOCUMENTED]
    found += [
        config,
        client,
        waits,
        info,
        built,
        skip,
        comment_item(info, built, site.comments["20000"][0]),
    ]
    found.append(project_read(site.projects[0], "10000", [KEY], NOW))
    found.append(
        offset_page(
            {"startAt": 0, "maxResults": 50, "total": 2, "issues": site.issues}, 0, "issues"
        )
    )
    found.append(Counted(list(site.issues), {"JIRA-CANARY-55"}, 2))
    found += [Tally(), first_pass(NOW), Needed(("JIRA-CANARY-56",), ("JIRA-CANARY-57",))]
    return found


@pytest.mark.anyio
async def test_canaries_never_appear_in_sync(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    site = _leaky_site()
    tag = "JIRA-CANARY-"
    broken = [
        status(api("issue", "20000", query=[("fields", ISSUE_FIELDS)]), 500, media="text/plain"),
        reply(api("issue", "20001", query=[("fields", BASE_FIELDS)]), b'{"JIRA-CANARY-54": ['),
    ]
    results = await _calls(site) + await _calls(_leaky_site(), *broken)
    errors = [r for r in results if isinstance(r, BaseException)]
    assert errors
    assert len(errors) < len(results)
    for error in errors:
        assert isinstance(error, BaseException)
        assert_clean_text(error, tag)
        assert_clean_text(error, KEY)
    for value in await _package_values(site):
        assert_repr_clean(value, tag)
        assert_repr_clean(value, KEY)
    assert caplog.records
    for text in _texts_of(caplog.records):
        assert tag.lower() not in text.lower(), text
        assert KEY.lower() not in text.lower(), text
    for record in (r for r in caplog.records if r.name.startswith("brain.connectors")):
        fields = getattr(record, "fields", {})
        assert set(fields) <= SYNC_FIELDS, fields
        assert set(fields.get("reasons", {})) <= set(REASONS), fields
    assert TOKEN not in caplog.text


def assert_clean_text(error: BaseException, tag: str) -> None:
    """As :func:`assert_clean` without the chain rule: the checked connector may chain."""
    for current in _chain(error):
        texts = [str(current), repr(current), *map(str, current.args), *map(repr, current.args)]
        for text in texts:
            assert tag.lower() not in text.lower(), text
