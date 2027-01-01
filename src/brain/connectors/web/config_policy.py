"""The crawl settings of a web source, parsed from ``Source.config`` (pure; criterion 8).

This module reads these top-level keys and ignores every other one (the item that owns the whole
web configuration checks for unknown keys, decision 10 of ``docs/work/M04-2.md``):

``seeds`` (required, 1 to 100 objects ``{"url": ...}``), ``include`` (1 to 200 rule objects; one
rule per seed is derived when absent), ``exclude`` (0 to 200 rule objects), ``max_depth`` (0 to 50,
default 10), ``max_pages`` (1 to 1 000 000, default 10 000), ``max_query_variants`` (1 to 10 000,
default 100), ``drop_query_params`` (0 to 100 objects with exactly one of ``name`` and ``prefix``)
and ``sort_query`` (default false). A rule object has only ``scheme``, ``host``, ``subdomains``,
``port`` and ``path_prefix`` (see ``scope_policy``). An exclude rule without ``host`` matches every
host, and one without ``port`` every port; an include rule without ``port`` means the default port
of the URL's scheme. The ``path_prefix`` of an exclude rule covers other spellings of its paths too.
A seed that an exclude rule covers is refused.

Types are exact: a ``bool`` is not an ``int``, and a list is exactly ``list`` or ``tuple`` (as
``Source.config`` holds it). Every string passes ``connector_api.text_ok`` with the URL bound. A
refused setting raises ``WebConfigError`` whose text comes from a fixed table by setting name and
the 1-based position of the entry in its list, never from a value (an error text must not leak
what an operator typed). Each error is raised outside any ``except`` block, so no exception
context carries a value either.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from brain.connectors.web import host_policy, path_policy, query_policy, url_policy
from brain.connectors.web.query_policy import QueryRule, QueryRules
from brain.connectors.web.scope_policy import Scope, ScopeRule
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

KEYS = (
    "seeds",
    "include",
    "exclude",
    "max_depth",
    "max_pages",
    "max_query_variants",
    "drop_query_params",
    "sort_query",
)
DEFAULT_MAX_DEPTH = 10
DEFAULT_MAX_PAGES = 10_000
DEFAULT_MAX_QUERY_VARIANTS = 100
_RULE_KEYS = frozenset({"scheme", "host", "subdomains", "port", "path_prefix"})
_VISIBLE = frozenset(chr(code) for code in range(0x21, 0x7F)) - frozenset("&=#")


class WebConfigError(connector_api.SettingsRefused):
    """A web setting is refused. The text is fixed: it names the setting, never its value."""


class _Bad(Exception):
    """Internal: a setting key (one of ``KEYS`` or ``""``) and a 1-based entry position."""

    def __init__(self, key: str, position: int | None = None) -> None:
        super().__init__()
        self.key = key
        self.position = position


def _message(key: str, position: int | None) -> str:
    name = key if key in KEYS else ""
    if name == "":
        return "web settings are invalid"
    if position is None:
        return f"web setting '{name}' is invalid"
    return f"web setting '{name}' entry {position} is invalid"


@dataclass(frozen=True)
class CrawlConfig:
    """The parsed settings (exact types, frozen)."""

    seeds: tuple[WebUrl, ...]
    scope: Scope
    max_depth: int = DEFAULT_MAX_DEPTH
    max_pages: int = DEFAULT_MAX_PAGES
    max_query_variants: int = DEFAULT_MAX_QUERY_VARIANTS
    query: QueryRules = QueryRules()  # noqa: RUF009

    def __post_init__(self) -> None:
        ok = (
            type(self.seeds) is tuple
            and all(type(seed) is WebUrl for seed in self.seeds)
            and type(self.scope) is Scope
            and type(self.query) is QueryRules
            and all(type(n) is int for n in (self.max_depth, self.max_pages))
            and type(self.max_query_variants) is int
        )
        if not ok:
            raise connector_api.InvalidValue("not a crawl configuration")


def _text(value: object, key: str, position: int | None = None) -> str:
    if type(value) is not str or not connector_api.text_ok(value, connector_api.MAX_URL_BYTES):
        raise _Bad(key, position)
    return value


def _int(config: Mapping[object, object], key: str, default: int, low: int, high: int) -> int:
    if key not in config:
        return default
    value = config[key]
    if type(value) is not int or not low <= value <= high:
        raise _Bad(key)
    return value


def _entries(value: object, key: str, low: int, high: int) -> list[object]:
    if type(value) not in (list, tuple) or not isinstance(value, list | tuple):
        raise _Bad(key)
    if not low <= len(value) <= high:
        raise _Bad(key)
    return list(value)


def _object(
    value: object, key: str, position: int, allowed: frozenset[str]
) -> Mapping[object, object]:
    if type(value) not in (dict, MappingProxyType) or not isinstance(value, Mapping):
        raise _Bad(key, position)
    if not all(type(name) is str and name in allowed for name in value):
        raise _Bad(key, position)
    return value


def _drop_rules(config: Mapping[object, object]) -> QueryRules:
    sort = config.get("sort_query", False)
    if type(sort) is not bool:
        raise _Bad("sort_query")
    rules: list[QueryRule] = []
    for position, item in enumerate(
        _entries(config.get("drop_query_params", ()), "drop_query_params", 0, 100), 1
    ):
        entry = _object(item, "drop_query_params", position, frozenset({"name", "prefix"}))
        if len(entry) != 1:
            raise _Bad("drop_query_params", position)
        ((kind, value),) = entry.items()
        text = _text(value, "drop_query_params", position)
        if not 1 <= len(text) <= 200 or not set(text) <= _VISIBLE:
            raise _Bad("drop_query_params", position)
        rules.append(QueryRule(str(kind), query_policy.normalise_rule_value(text)))
    return QueryRules(tuple(rules), sort)


def _rule(item: object, key: str, position: int, host_required: bool) -> ScopeRule:
    entry = _object(item, key, position, _RULE_KEYS)
    scheme = entry.get("scheme")
    if "scheme" in entry and (type(scheme) is not str or scheme not in url_policy.SCHEMES):
        raise _Bad(key, position)
    host = None
    if "host" in entry:
        host = host_policy.normal_host(_text(entry["host"], key, position))
        if host is None:
            raise _Bad(key, position)
    if (host is None and host_required) or (host is None and "path_prefix" not in entry):
        raise _Bad(key, position)
    subdomains = entry.get("subdomains", False)
    port = entry.get("port")
    if type(subdomains) is not bool or (subdomains and not _subdomain_host(host)):
        raise _Bad(key, position)
    if "port" in entry and (type(port) is not int or not 1 <= port <= host_policy.MAX_PORT):
        raise _Bad(key, position)
    prefix = _text(entry.get("path_prefix", "/"), key, position)
    if not prefix.startswith("/"):
        raise _Bad(key, position)
    return ScopeRule(
        scheme if type(scheme) is str else None,
        host,
        subdomains,
        port if type(port) is int else None,
        path_policy.normalise_path(prefix),
    )


def _subdomain_host(host: str | None) -> bool:
    return (
        host is not None
        and not host_policy.is_ip_literal(host)
        and host_policy.label_count(host) >= 2
    )


def _seeds(config: Mapping[object, object], rules: QueryRules) -> tuple[WebUrl, ...]:
    if "seeds" not in config:
        raise _Bad("seeds")
    seeds: list[WebUrl] = []
    for position, item in enumerate(_entries(config["seeds"], "seeds", 1, 100), 1):
        entry = _object(item, "seeds", position, frozenset({"url"}))
        if "url" not in entry:
            raise _Bad("seeds", position)
        url = url_policy.normalise(_text(entry["url"], "seeds", position), query=rules)
        if type(url) is not WebUrl or url in seeds:
            raise _Bad("seeds", position)
        seeds.append(url)
    return tuple(seeds)


def _derived(seeds: tuple[WebUrl, ...]) -> tuple[ScopeRule, ...]:
    rules: dict[ScopeRule, None] = {}
    for seed in seeds:
        prefix = seed.path[: seed.path.rfind("/") + 1]
        rules[ScopeRule(seed.scheme, seed.host, False, seed.port, prefix)] = None
    return tuple(rules)


def _scope(config: Mapping[object, object], seeds: tuple[WebUrl, ...]) -> Scope:
    include = _derived(seeds)
    if "include" in config:
        entries = _entries(config["include"], "include", 1, 200)
        include = tuple(_rule(item, "include", n, True) for n, item in enumerate(entries, 1))
    exclude = tuple(
        _rule(item, "exclude", n, False)
        for n, item in enumerate(_entries(config.get("exclude", ()), "exclude", 0, 200), 1)
    )
    return Scope(include, exclude)


def _parse(config: object) -> CrawlConfig:
    if type(config) not in (dict, MappingProxyType) or not isinstance(config, Mapping):
        raise _Bad("")
    settings: Mapping[object, object] = config
    rules = _drop_rules(settings)
    seeds = _seeds(settings, rules)
    scope = _scope(settings, seeds)
    for position, seed in enumerate(seeds, 1):
        if scope.check(seed) is not None:
            raise _Bad("seeds", position)
    return CrawlConfig(
        seeds,
        scope,
        _int(settings, "max_depth", DEFAULT_MAX_DEPTH, 0, 50),
        _int(settings, "max_pages", DEFAULT_MAX_PAGES, 1, 1_000_000),
        _int(settings, "max_query_variants", DEFAULT_MAX_QUERY_VARIANTS, 1, 10_000),
        rules,
    )


def parse_config(config: object) -> CrawlConfig:
    """The crawl settings of ``Source.config``, or a ``WebConfigError`` with fixed text."""
    try:
        return _parse(config)
    except _Bad as bad:
        failure = bad
    raise WebConfigError(_message(failure.key, failure.position), failure.key) from None


def parse_rules(include: object, exclude: object = ()) -> Scope:
    """Only the ``include`` and ``exclude`` lists, without seeds (for tests and for later items
    that keep rules of their own); the same checks and errors as ``parse_config``."""
    try:
        config: dict[object, object] = {"include": include, "exclude": exclude}
        return _scope(config, ())
    except _Bad as bad:
        failure = bad
    raise WebConfigError(_message(failure.key, failure.position), failure.key) from None
