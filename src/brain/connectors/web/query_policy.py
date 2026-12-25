"""Query normal form (pure): escapes, empty parts, dropped parameters and optional sorting.

The query is normalised as a path is (``/`` and ``?`` allowed, ``+`` kept as it is and never read
as a space), split on ``&`` only (never on ``;``), and its empty parts are removed. A part whose
name (the text before the first ``=``, or the whole part, compared case-sensitively after the
escapes are normalised) matches a ``QueryRule`` of ``QueryRules.drop`` is removed: kind ``name``
matches the name exactly, kind ``prefix`` a name that starts with the value. With ``sort`` true the
parts are sorted by name in code-point order, stably (repeated names keep their relative order);
by default their order is kept, because servers may read it (decision 3). An empty result is
``None``: the URL has no query.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.web import percent_policy
from brain.core import connector_api

RULE_KINDS = ("name", "prefix")


@dataclass(frozen=True)
class QueryRule:
    """One dropped parameter: ``kind`` is ``name`` (exact) or ``prefix``; ``value`` is its text in
    the query's normal form (see :func:`normalise_rule_value`)."""

    kind: str
    value: str

    def __post_init__(self) -> None:
        if type(self.kind) is not str or self.kind not in RULE_KINDS:
            raise connector_api.InvalidValue("query rule kind must be name or prefix")
        if not connector_api.text_ok(self.value, connector_api.MAX_URL_BYTES) or self.value == "":
            raise connector_api.InvalidValue("query rule value must be non-empty text")


@dataclass(frozen=True)
class QueryRules:
    """What the query of every URL of a source goes through (exact types, frozen)."""

    drop: tuple[QueryRule, ...] = ()
    sort: bool = False

    def __post_init__(self) -> None:
        if type(self.drop) is not tuple or any(type(rule) is not QueryRule for rule in self.drop):
            raise connector_api.InvalidValue("drop must be a tuple of QueryRule")
        if type(self.sort) is not bool:
            raise connector_api.InvalidValue("sort must be a bool")


def normalise_rule_value(text: str) -> str:
    """A rule's name or prefix in the same normal form as the query it is compared with."""
    return percent_policy.normalise_component(text, percent_policy.QUERY_ALLOWED)


def part_name(part: str) -> str:
    return part.partition("=")[0]


def _kept(parts: list[str], drop: tuple[QueryRule, ...]) -> list[str]:
    """The parts that no rule drops. A name is looked up once for each kind of rule and not tried
    against every rule: the rules are the operator's, the parts are the page's."""
    names = frozenset(rule.value for rule in drop if rule.kind == "name")
    prefixes = tuple(rule.value for rule in drop if rule.kind == "prefix")

    def dropped(name: str) -> bool:
        return name in names or name.startswith(prefixes)

    return [part for part in parts if not dropped(part_name(part))]


def normalise_query(raw: str | None, rules: QueryRules) -> str | None:
    """The normal query, or ``None`` when nothing is left (also for ``raw`` ``None`` or empty)."""
    if not raw:
        return None
    escaped = percent_policy.normalise_component(raw, percent_policy.QUERY_ALLOWED)
    parts = [part for part in escaped.split("&") if part != ""]
    if rules.drop:
        parts = _kept(parts, rules.drop)
    if rules.sort:
        parts.sort(key=part_name)
    return "&".join(parts) or None
