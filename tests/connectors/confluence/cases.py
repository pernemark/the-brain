# mypy: disable-error-code="arg-type,list-item"
"""Synthetic inputs that must raise, shared by the M06-1 tests (criteria 2, 3, 6, 7 and 13).

Synthetic: invented names under ``example.org``. Every function takes a ``tag`` that is put into
every name, key, space key, content id and base-URL path, so the canary test can look for it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo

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

from brain.connectors.confluence import AccessInput, instance_key
from brain.core.connector_api import ItemGone, PermissionUnknown

Case = tuple[str, object, type[Exception]]


class Text(str):
    """A ``str`` subclass: refused where the model wants exactly ``str``."""


class B(int):
    """An ``int`` subclass given where ``bool`` is expected."""


class OddZone(tzinfo):
    """A ``tzinfo`` that is neither ``timezone`` nor ``ZoneInfo``."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "odd"


class LaterDatetime(datetime):
    """A ``datetime`` subclass."""


def _deleted(value: AccessInput, name: str) -> AccessInput:
    object.__delattr__(value, name)
    return value


def malformed(tag: str = "x") -> list[Case]:
    """Inputs of criterion 2: each raises :class:`PermissionUnknown`."""
    key = f"SP{tag}"
    instance = instance_key(f"https://wiki.example.org/{tag}")

    def base(**kwargs: object) -> AccessInput:
        kwargs.setdefault("space_value", space(grants([f"u{tag}"], [f"g{tag}".lower()]), key=key))
        kwargs.setdefault("content", node(f"c{tag}", space_key=key))
        return access(instance=instance, **kwargs)

    def page(ident: str, **kwargs: object) -> object:
        return node(f"{ident}{tag}", space_key=kwargs.pop("space_key", key), **kwargs)

    unknown = PermissionUnknown
    good = base()
    cases: list[Case] = [
        ("input not AccessInput", {"instance": instance}, unknown),
        ("instance not str", replace(good, instance=5), unknown),
        ("instance with slash", replace(good, instance=f"a/{tag}"), unknown),
        ("space not Space", replace(good, space=f"s{tag}"), unknown),
        ("site not SiteAnonymous", replace(good, site=None), unknown),
        ("content id not str", base(content=node(7, space_key=key)), unknown),
        ("status str subclass", base(content=page("c", status=Text("current"))), unknown),
        (
            "anonymous flag bool subclass",
            replace(good, space=replace(good.space, anonymous=B(1))),
            unknown,
        ),
        ("site flag bool subclass", replace(good, site=site(B(1))), unknown),
        (
            "complete bool subclass",
            base(content=page("c", restriction=grants([f"u{tag}"], complete=B(1)))),
            unknown,
        ),
        (
            "users a set",
            base(content=page("c", restriction=replace(grants(), users={user(f"u{tag}")}))),
            unknown,
        ),
        (
            "groups a frozenset",
            base(content=page("c", restriction=replace(grants(), groups=frozenset({f"g{tag}"})))),
            unknown,
        ),
        ("group name not str", base(content=page("c", restriction=grants(groups=[5]))), unknown),
        (
            "group name not folded",
            base(content=page("c", restriction=grants(groups=[f"G{tag}"]))),
            unknown,
        ),
        ("user key not str", base(content=page("c", restriction=grants([user(5)]))), unknown),
        (
            "user key str subclass",
            base(content=page("c", restriction=grants([user(Text(f"u{tag}"))]))),
            unknown,
        ),
        (
            "user active not bool",
            base(content=page("c", restriction=grants([user(f"u{tag}", 1)]))),
            unknown,
        ),
        (
            "user grant not UserGrant",
            base(content=page("c", restriction=grants([(f"u{tag}", True)]))),
            unknown,
        ),
        (
            "unknown entries negative",
            base(content=page("c", restriction=grants([f"u{tag}"], unknown_entries=-1))),
            unknown,
        ),
        (
            "unknown entries a bool",
            base(content=page("c", restriction=grants([f"u{tag}"], unknown_entries=True))),
            unknown,
        ),
        ("restriction of a wrong type", base(content=page("c", restriction=f"r{tag}")), unknown),
        ("naive time", base(content=page("c", read_at=datetime(2026, 1, 1))), unknown),
        (
            "future time",
            base(content=page("c", read_at=datetime.now(UTC) + timedelta(days=1))),
            unknown,
        ),
        (
            "foreign tzinfo",
            base(content=page("c", read_at=datetime(2026, 1, 1, tzinfo=OddZone()))),
            unknown,
        ),
        (
            "datetime subclass",
            base(content=page("c", read_at=LaterDatetime(2026, 1, 1, tzinfo=UTC))),
            unknown,
        ),
        (
            "membership members a set",
            base(memberships=[replace(membership(f"g{tag}", []), members={f"u{tag}"})]),
            unknown,
        ),
        (
            "membership complete not bool",
            base(memberships=[membership(f"g{tag}", [], complete=B(1))]),
            unknown,
        ),
        (
            "duplicate membership",
            base(memberships=[membership(f"g{tag}", []), membership(f"g{tag}", [])]),
            unknown,
        ),
        ("user state active not bool", base(user_states=[state(f"u{tag}", B(1))]), unknown),
        ("duplicate user state", base(user_states=[state(f"u{tag}"), state(f"u{tag}")]), unknown),
        ("ancestors a generator", replace(good, ancestors=(n for n in [page("a")])), unknown),
        ("duplicate node id", base(ancestors=[page("a"), page("a")]), unknown),
        ("content among its ancestors", base(ancestors=[page("c")]), unknown),
        (
            "ancestor in another space",
            base(ancestors=[page("a", space_key=f"OTHER{tag}")]),
            unknown,
        ),
        ("content in another space", base(content=page("c", space_key=f"OTHER{tag}")), unknown),
        ("ancestor not a page", base(ancestors=[page("a", kind="blogpost")]), unknown),
        (
            "blog post with ancestors",
            base(content=page("c", kind="blogpost"), ancestors=[page("a")]),
            unknown,
        ),
        ("attachment with no container", base(content=page("c", kind="attachment")), unknown),
        ("comment with no container", base(content=page("c", kind="comment")), unknown),
        (
            "container not a page or blog post",
            base(content=page("c", kind="attachment"), container=page("k", kind="comment")),
            unknown,
        ),
        ("page with a container", base(content=page("c"), container=page("k")), unknown),
        (
            "attachment of a blog post with ancestors",
            base(
                content=page("c", kind="attachment"),
                container=page("k", kind="blogpost"),
                ancestors=[page("a")],
            ),
            unknown,
        ),
        ("unknown content type", base(content=page("c", kind="whiteboard")), unknown),
        ("attribute deleted", _deleted(base(), "site"), unknown),
    ]
    return cases


def failing(tag: str = "x") -> list[Case]:
    """Inputs of criteria 3 and 7 that raise ``ItemGone`` or ``PermissionUnknown``."""
    key = f"SP{tag}"
    instance = instance_key(f"https://wiki.example.org/{tag}")
    staff = f"g{tag}".lower()

    def base(**kwargs: object) -> AccessInput:
        kwargs.setdefault(
            "space_value", space(grants([f"u{tag}"], [staff]), key=key, anonymous=True)
        )
        kwargs.setdefault("site_value", site(True))
        kwargs.setdefault("content", node(f"c{tag}", space_key=key))
        return access(instance=instance, **kwargs)

    def page(ident: str, **kwargs: object) -> object:
        return node(f"{ident}{tag}", space_key=key, **kwargs)

    gone, unknown = ItemGone, PermissionUnknown
    cases: list[Case] = []
    for status in ("trashed", "deleted", "draft"):
        cases.append((f"content {status}", base(content=page("c", status=status)), gone))
        cases.append(
            (
                f"container {status}",
                base(content=page("c", kind="attachment"), container=page("k", status=status)),
                gone,
            )
        )
        cases.append(
            (
                f"comment container {status}",
                base(
                    content=page("c", kind="comment"),
                    container=page("k", kind="blogpost", status=status),
                ),
                gone,
            )
        )
    many = [page(f"a{i}-") for i in range(1001)]
    wide = grants(groups=[f"{staff}-{i}" for i in range(10_001)])
    cases += [
        ("content historical", base(content=page("c", status="historical")), unknown),
        ("content invented status", base(content=page("c", status=f"odd{tag}")), unknown),
        ("ancestor trashed", base(ancestors=[page("a", status="trashed")]), unknown),
        (
            "container historical",
            base(content=page("c", kind="attachment"), container=page("k", status="historical")),
            unknown,
        ),
        (
            "space unknown",
            base(space_value=space(grants(groups=[staff]), key=key, status="unknown")),
            unknown,
        ),
        ("content restriction unknown", base(content=page("c", restriction=None)), unknown),
        ("ancestor restriction unknown", base(ancestors=[page("a", restriction=None)]), unknown),
        (
            "container restriction unknown",
            base(content=page("c", kind="attachment"), container=page("k", restriction=None)),
            unknown,
        ),
        (
            "incomplete empty listing",
            base(content=page("c", restriction=grants(complete=False))),
            unknown,
        ),
        (
            "incomplete empty ancestor listing",
            base(ancestors=[page("a", restriction=grants(complete=False))]),
            unknown,
        ),
        (
            "incomplete empty space listing",
            base(space_value=space(grants(complete=False), key=key, anonymous=True)),
            unknown,
        ),
        ("1001 ancestors", base(ancestors=many), unknown),
        ("10001 principals", base(space_value=space(wide, key=key)), unknown),
    ]
    return cases


def all_raising(tag: str = "x") -> list[Case]:
    return malformed(tag) + failing(tag)
