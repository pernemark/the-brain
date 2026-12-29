"""``permissions()`` (M06-15 criteria 4 and 8). Synthetic."""

from __future__ import annotations

from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionUnknown,
)

from .server import GATEWAY, Cloud, Model, checked, group, licensed, small_model, source, user

pytestmark = pytest.mark.anyio

STAFF = {group("staff"), user("u-ann")}


async def read(cloud: Cloud, ident: str = "11") -> set[str]:
    evidence = await checked().permissions(source(cloud), ItemRef(ident, "ENG/x"))
    return {p.value for p in evidence.principals}


def restricted() -> Model:
    """Page 11 under page 10 under folder 5, with a view restriction on 5 and on 11."""
    model = small_model()
    for ident, readers in (("5", [("group", "leads"), ("user", "u-ann")]), ("11", [])):
        model.nodes[ident].state = "VIEW_RESTRICTED"
        model.nodes[ident].readers = readers
    model.nodes["11"].readers = [("group", "staff"), ("user", "u-ann")]
    return model


@pytest.mark.parametrize("ident", ["10", "11", "blog20", "att30"])
async def test_an_open_item_has_the_space(ident: str) -> None:
    assert await read(Cloud(small_model()), ident) == STAFF


async def test_every_restriction_above_holds() -> None:
    cloud = Cloud(restricted())
    # u-cat is in staff and leads; u-ann is named everywhere.
    assert await read(cloud) == {user("u-ann"), user("u-cat")}
    assert await read(cloud, "att30") == {user("u-ann"), user("u-cat")}


async def test_roles_and_the_licensed_class() -> None:
    model = small_model()
    model.mode = "ROLES"
    model.grants = [("access_class", "all-licensed-users")]
    assert await read(Cloud(model)) == {licensed()}
    model.mode = "ROLES_TRANSITION"
    with pytest.raises(PermissionUnknown):
        await read(Cloud(model))


async def test_more_above_than_fits_an_answer() -> None:
    model = small_model()
    parent = "11"
    for n in range(60, 66):
        model.add(str(n), "page", f"Deep {n}", parent=parent)
        parent = str(n)
    model.nodes["5"].state = "VIEW_RESTRICTED"
    model.nodes["5"].readers = [("user", "u-ann")]
    cloud = Cloud(model)
    assert await read(cloud, parent) == {user("u-ann")}
    assert len([p for p in cloud.paths() if p.endswith("/ancestors")]) > 6


async def test_only_get_and_the_bulk_post_leave() -> None:
    cloud = Cloud(restricted())
    await read(cloud, "att30")
    await checked().discover(source(cloud))
    await checked().changes(source(cloud), None)
    await checked().fetch(source(cloud), ItemRef("att30", "ENG/x"))
    posts = {s.url for s in cloud.sent if s.method != "GET"}
    assert posts == {"https://site.example.test/wiki/api/v2/users-bulk"}


async def _reads(model: Model, ident: str) -> list[str]:
    cloud = Cloud(model)
    await read(cloud, ident)
    return cloud.paths()


@pytest.mark.parametrize("damage", ["403", "404", "500", "malformed"])
@pytest.mark.parametrize("ident", ["11", "att30"])
@pytest.mark.parametrize("mode", ["PRE_ROLES", "ROLES"])
async def test_each_read_refused_or_malformed(damage: str, ident: str, mode: str) -> None:
    model = restricted()
    model.mode = mode
    asked = await _reads(model, ident)
    assert len(asked) > 10
    for position in range(len(asked)):
        cloud = Cloud(model)

        async def fail(path: str, at: int = position, on: Cloud = cloud) -> None:
            if len(on.sent) != at + 1:
                on.fail, on.tamper = {}, None
            elif damage == "malformed":
                on.tamper = lambda p, q, b: []
            else:
                on.fail = {"/": int(damage)}

        cloud.hook = fail
        own = asked[position] == asked[0]  # the read of the item, and its second read
        expected: tuple[type[Exception], ...] = (PermissionUnknown,)
        if own and damage in ("403", "404"):
            expected = (ItemDenied,) if damage == "403" else (ItemGone,)
        with pytest.raises(expected):
            await read(cloud, ident)


async def test_missing_parts_are_unknown() -> None:
    cases: list[tuple[str, str]] = [
        ("/pages/11", "spaceId"),
        ("/pages/11", "status"),
        ("/spaces/900", "key"),
        ("/spaces/900", "status"),
        ("/space-role-mode", "mode"),
        ("/permissions", "results"),
        ("/restriction-state", "state"),
        ("/ancestors", "results"),
        ("/membersByGroupId", "results"),
        ("/users-bulk", "results"),
    ]
    for suffix, key in cases:
        cloud = Cloud(restricted())

        def tamper(
            path: str, query: dict[str, str], body: Any, suffix: str = suffix, key: str = key
        ) -> Any:
            if path.endswith(suffix):
                return {k: v for k, v in body.items() if k != key}
            return body

        cloud.tamper = tamper
        with pytest.raises(PermissionUnknown):
            await read(cloud)


@pytest.mark.parametrize(
    "answer",
    [
        ("without_parent", "11"),
        ("empty_with_parent", "11"),
        ("list_without_parent", "10"),
        ("embed", "11"),
        ("loop", "11"),
    ],
)
async def test_the_list_above_must_lead_to_the_parent(answer: tuple[str, str]) -> None:
    kind, ident = answer
    cloud = Cloud(small_model())

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if kind == "list_without_parent" and path.endswith(f"/pages/{ident}"):
            return {k: v for k, v in body.items() if k != "parentId"}
        if not path.endswith("/ancestors"):
            return body
        first = path.endswith(f"/pages/{ident}/ancestors")
        if kind == "without_parent" and first:
            return {**body, "results": body["results"][:-1]}
        if kind == "empty_with_parent" and first:
            return {**body, "results": []}
        if kind == "embed" and first:
            return {**body, "results": [{"id": "5", "type": "embed"}, *body["results"][1:]]}
        if kind == "loop" and not first:
            return {**body, "results": [{"id": "10", "type": "page"}]}
        return body

    cloud.tamper = tamper
    with pytest.raises(PermissionUnknown):
        await read(cloud, ident)


@pytest.mark.parametrize("base", [None, "https://other.example.test/wiki"])
@pytest.mark.parametrize("ident", ["10", "blog20", "att30"])
async def test_the_site_of_the_item_answer(base: str | None, ident: str) -> None:
    cloud = Cloud(small_model(), api=GATEWAY)
    assert await read(cloud, ident) == STAFF
    cloud.base_link = base
    cloud.sent.clear()
    with pytest.raises(PermissionUnknown):
        await read(cloud, ident)
    assert len(cloud.sent) == 1
    with pytest.raises(ConnectorError):
        await checked().fetch(source(cloud), ItemRef(ident, "ENG/x"))


@pytest.mark.parametrize("what", ["parent", "above", "space", "holder"])
async def test_a_page_moved_during_the_call(what: str) -> None:
    model = small_model()
    model.space_of("OPS", "901")
    model.add("7", "folder", "Other")
    model.add("12", "page", "Holder")
    cloud = Cloud(model)

    async def move(path: str) -> None:
        if not path.endswith("/users-bulk"):
            return
        if what == "parent":
            model.nodes["11"].parent = "5"
        elif what == "above":
            model.nodes["10"].parent = "7"
        elif what == "space":
            model.nodes["11"].space = "901"
        else:
            model.attachments["att30"].holder = "12"

    cloud.hook = move
    with pytest.raises(PermissionUnknown):
        await read(cloud, "att30" if what == "holder" else "11")


@pytest.mark.parametrize("status", ["trashed", "deleted", "draft"])
async def test_gone_items(status: str) -> None:
    model = small_model()
    model.nodes["10"].status = status
    for ident in ("10", "att30"):
        with pytest.raises(ItemGone):
            await read(Cloud(model), ident)


async def test_an_item_of_a_space_that_is_not_configured_is_unknown() -> None:
    model = small_model()
    model.space_of("OPS", "901")
    model.add("50", "page", "Other", space="OPS")
    with pytest.raises(PermissionUnknown):
        await read(Cloud(model), "50")
    with pytest.raises(PermissionUnknown):
        await read(Cloud(model), "nonsense")


async def test_the_bounds_of_groups_and_accounts() -> None:
    model = small_model()
    model.nodes["11"].state = "VIEW_RESTRICTED"
    model.nodes["11"].readers = [("group", f"g{n:02}") for n in range(25)]
    model.groups |= {f"g{n:02}": ["u-ann"] for n in range(25)}
    model.users |= {f"u{n:04}": model.users["u-ann"] for n in range(1100)}
    model.groups["g00"] = sorted(a for a in model.users if a.startswith("u0"))
    cloud = Cloud(model)
    cloud.page_size = 200
    await read(cloud)
    assert len({p for p in cloud.paths() if p.endswith("/membersByGroupId")}) == 20
    assert len([p for p in cloud.paths() if p.endswith("/users-bulk")]) == 4
    assert max(len(s.body) for s in cloud.sent) < 250 * 12


async def test_the_budget_ends_the_call() -> None:
    model = small_model()
    parent = "11"
    for n in range(1000, 1999):
        model.add(str(n), "page", f"Deep {n}", parent=parent)
        parent = str(n)
    cloud = Cloud(model)
    cloud.page_size = 1
    with pytest.raises(PermissionUnknown):
        await read(cloud, parent)
    assert len(cloud.sent) <= 4000


async def test_short_pages_of_the_lists_by_start() -> None:
    cloud = Cloud(restricted())
    cloud.page_size = 1
    assert await read(cloud) == {user("u-ann"), user("u-cat")}
    starts = [s.url for s in cloud.sent if "membersByGroupId" in s.url]
    assert [u for u in starts if "start=1&" in u]


def _without(body: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k != key}


async def _refused(cloud: Cloud, suffix: str, change: Any, ident: str) -> None:
    """``permissions`` of ``ident`` is unknown when the answers at ``suffix`` are changed."""
    cloud.tamper = lambda path, query, body: change(body) if path.endswith(suffix) else body
    with pytest.raises(PermissionUnknown):
        await read(cloud, ident)


@pytest.mark.parametrize(("ident", "suffix"), [("11", "/pages/11"), ("att30", "/pages/10")])
@pytest.mark.parametrize("parent", ["absent", 10, "x", ""])
async def test_a_parent_that_is_not_said(ident: str, suffix: str, parent: object) -> None:
    """With an empty list above, as if the account could see nothing of what is there."""
    cloud = Cloud(restricted())

    def change(body: dict[str, Any]) -> Any:
        if parent == "absent":
            return _without(body, "parentId")
        return {**body, "parentId": parent}

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if path.endswith("/ancestors"):
            return {**body, "results": []}
        return change(body) if path.endswith(suffix) else body

    cloud.tamper = tamper
    with pytest.raises(PermissionUnknown):
        await read(cloud, ident)


async def test_a_page_at_the_top_says_null() -> None:
    model = small_model()
    model.nodes["10"].parent = None
    assert await read(Cloud(model), "10") == STAFF


async def test_a_blog_post_with_a_parent() -> None:
    await _refused(
        Cloud(small_model()), "/blogposts/20", lambda b: {**b, "parentId": "5"}, "blog20"
    )


@pytest.mark.parametrize(
    ("ident", "suffix", "other"),
    [("11", "/pages/11", "10"), ("att30", "/pages/10", "11"), ("11", "/spaces/900", "901")],
)
async def test_an_answer_about_something_else(ident: str, suffix: str, other: str) -> None:
    await _refused(Cloud(small_model()), suffix, lambda b: {**b, "id": other}, ident)


async def test_an_attachment_held_by_two() -> None:
    await _refused(
        Cloud(small_model()),
        "/attachments/att30",
        lambda b: {**b, "blogPostId": "20"},
        "att30",
    )


async def test_an_archived_attachment_of_a_live_page() -> None:
    model = small_model()
    model.attachments["att30"].status = "archived"
    with pytest.raises(PermissionUnknown):
        await read(Cloud(model), "att30")


async def test_the_budget_is_what_ends_a_long_chain() -> None:
    """Below the bound of the chain itself: only the budget can end this call."""
    model = small_model()
    parent = "11"
    for n in range(1000, 1980):
        node = model.add(str(n), "page", f"Deep {n}", parent=parent)
        node.state, node.readers = "VIEW_RESTRICTED", [("user", "u-ann"), ("user", "u-bob")]
        parent = node.id
    cloud = Cloud(model)
    cloud.page_size = 1
    with pytest.raises(PermissionUnknown):
        await read(cloud, parent)
    assert len(cloud.sent) == 4000
