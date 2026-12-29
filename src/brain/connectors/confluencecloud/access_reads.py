"""``permissions()`` for Confluence Cloud (M06-15 decision 9): read, build one ``AccessInput``,
map it with M06-14.

Reads, each with the platform clock read before it; nothing outlives the call:

1. the item itself (and, for an attachment, the page or blog post that holds it);
2. its space, the site's role mode and the lists that belong to the mode;
3. what stands above the page, to the top: the list goes on from its highest entry until an
   answer is empty. **The item's ``parentId`` is the last entry of the first answer**, and a page
   without one has an empty list, else the call raises: the reference does not say whether an
   entry that the account cannot see is left out;
4. the restriction state of each of these and of the item, and the entries only where it is
   ``VIEW_RESTRICTED``;
5. members of groups and states of accounts (:mod:`member_reads`);
6. **the item and the list above again**: if they differ, the page was moved meanwhile and the
   call raises.

A ``401``, ``403`` or ``404`` on any read but the item's own is ``PermissionUnknown``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from brain.connectors.confluencecloud.access_model import (
    PRE_ROLES,
    ROLES,
    AccessInput,
    Holder,
    Listing,
    Node,
    Role,
    RoleAssignment,
    Space,
    SpaceEntry,
    unknown,
)
from brain.connectors.confluencecloud.access_policy import (
    GONE_STATUSES,
    VIEW_RESTRICTED,
    AccessResult,
    map_access,
    named_groups,
    named_users,
)
from brain.connectors.confluencecloud.chain_policy import Chain, join_ancestors, parse_ancestors
from brain.connectors.confluencecloud.client import Client, Clock
from brain.connectors.confluencecloud.config import CloudConfig
from brain.connectors.confluencecloud.items import as_dict, attachment_holder
from brain.connectors.confluencecloud.items_policy import number, source_id
from brain.connectors.confluencecloud.listing import bodies
from brain.connectors.confluencecloud.member_reads import account_states, memberships
from brain.connectors.confluencecloud.restriction_policy import (
    parse_content_permissions,
    parse_restriction_state,
)
from brain.connectors.confluencecloud.site import check_evidence_site
from brain.connectors.confluencecloud.space_policy import (
    parse_role_assignments,
    parse_role_mode,
    parse_roles,
    parse_space_permissions,
)
from brain.core.connector_api import ItemGone

BUDGET = 4_000
LIMIT = (("limit", "250"),)


@dataclass(frozen=True, repr=False)
class Item:
    """The item and what holds it, as one reading saw them."""

    kind: str
    ident: str
    status: str
    holder_kind: str
    holder_id: str
    holder_status: str
    space_id: str
    parent_id: str | None

    def __repr__(self) -> str:
        return f"<Item {self.kind}>"


def _own(body: object, ident: str) -> tuple[dict[str, object], str]:
    found = as_dict(body)
    status = found.get("status")
    if found.get("id") != ident or type(status) is not str:
        raise unknown("a Confluence content read is not the item asked")
    return found, status


async def _item(client: Client, config: CloudConfig, kind: str, ident: str) -> Item:
    body = await client.get("v2", (f"{kind}s", ident), item=True)
    check_evidence_site(config, body)
    found, status = _own(body, ident)
    if status in GONE_STATUSES:
        raise ItemGone("the Confluence item is trashed, deleted or a draft")
    holder_kind, holder_id, holder_status = kind, ident, status
    if kind == "attachment":
        named = attachment_holder(found)
        if named is None:
            raise unknown("a Confluence attachment is not held by a page or blog post")
        holder_kind, holder_id = named
        held = await client.get("v2", (f"{holder_kind}s", holder_id))
        found, holder_status = _own(held, holder_id)
    space = number(found.get("spaceId"))
    # A page says null when it has no parent: an absent field says nothing (D5).
    if holder_kind == "page" and "parentId" not in found:
        raise unknown("a Confluence page read does not say what its parent is")
    parent = found.get("parentId")
    if space is None or (parent is not None and number(parent) is None):
        raise unknown("a Confluence content read is not in the documented shape")
    if holder_kind == "blogpost" and parent is not None:
        raise unknown("a Confluence blog post has something above it")
    return Item(kind, ident, status, holder_kind, holder_id, holder_status, space, number(parent))


async def _above(client: Client, item: Item) -> Chain:
    """What stands above the holder, up to the top."""
    if item.holder_kind == "blogpost":
        return Chain((), True)
    chain = Chain()
    kind, ident = item.holder_kind, item.holder_id
    first = True
    while not chain.reaches_top:
        body = await client.get("v2", (f"{kind}s", ident, "ancestors"), LIMIT)
        answer = parse_ancestors(body)
        if first:
            last = answer.entries[-1].id if answer.entries else None
            if last != item.parent_id:
                raise unknown("the list above a Confluence page does not lead to its parent")
            first = False
        chain = join_ancestors(chain, answer)
        if not chain.reaches_top:
            kind, ident = chain.nodes[0].type, chain.nodes[0].id
            if number(ident) is None:
                raise unknown("something above a Confluence item has no usable id")
    return chain


async def _listed[T](
    client: Client, parts: tuple[str, ...], query: tuple[tuple[str, str], ...], parse: object
) -> Listing[T]:
    """Every entry of one list of version 2, read to its end."""
    found: list[T] = []
    for body in await bodies(client, "v2", parts, query):
        found.extend(parse(body).entries)  # type: ignore[operator]
    return Listing(tuple(found), True)


async def _space(client: Client, config: CloudConfig, space_id: str, clock: Clock) -> Space:
    at = clock()
    body = as_dict(await client.get("v2", ("spaces", space_id)))
    key, kind, status = body.get("key"), body.get("type"), body.get("status")
    if body.get("id") != space_id or type(kind) is not str or type(status) is not str:
        raise unknown("a Confluence space read is not in the documented shape")
    if type(key) is not str or key not in config.spaces:
        raise unknown("the Confluence item is not in a configured space")
    mode = parse_role_mode(await client.get("v2", ("space-role-mode",)))
    permissions: Listing[SpaceEntry] | None = None
    assignments: Listing[RoleAssignment] | None = None
    roles: Listing[Role] | None = None
    if mode == PRE_ROLES:
        parts = ("spaces", space_id, "permissions")
        permissions = await _listed(client, parts, LIMIT, parse_space_permissions)
    elif mode == ROLES:
        parts = ("spaces", space_id, "role-assignments")
        assignments = await _listed(client, parts, LIMIT, parse_role_assignments)
        roles = await _listed(client, ("space-roles",), LIMIT, parse_roles)
    return Space(kind, status, mode, at, permissions, assignments, roles)


async def _node(client: Client, kind: str, ident: str, clock: Clock) -> Node:
    at = clock()
    resource = f"{kind}s"
    state = parse_restriction_state(await client.get("v2", (resource, ident, "restriction-state")))
    readers: Listing[Holder] | None = None
    if state == VIEW_RESTRICTED:
        parts = (resource, ident, "permissions")
        query = (("operation", "read"), *LIMIT)
        readers = await _listed(client, parts, query, parse_content_permissions)
    return Node(ident, kind, state, at, readers)


async def permissions(
    client: Client, config: CloudConfig, external_id: str, clock: Clock
) -> AccessResult:
    named = source_id(external_id)
    if named is None:
        raise unknown("the Confluence item reference is not one of this connector's")
    item = await _item(client, config, *named)
    space = await _space(client, config, item.space_id, clock)
    above = await _above(client, item)
    ancestors = [await _node(client, node.type, node.id, clock) for node in above.nodes]
    content = await _node(client, item.holder_kind, item.holder_id, clock)
    built = AccessInput(
        config.instance,
        space,
        content,
        content_status=item.holder_status,
        ancestors=tuple(ancestors),
        reaches_top=above.reaches_top,
        attachment_status=item.status if item.kind == "attachment" else None,
    )
    listings, members = await memberships(client, named_groups(built), clock)
    ids = [*named_users(built), *(account.id for account in members)]
    states = await account_states(client, ids, clock)
    built = replace(built, memberships=tuple(listings), accounts=(*members, *states))
    again = await _item(client, config, *named)
    if again != item or await _above(client, again) != above:
        raise unknown("the Confluence item was moved while its permissions were read")
    return map_access(built)
