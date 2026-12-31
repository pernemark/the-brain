"""What a person has to look at before settings are used: from where the platform will read, and
who will see it (``docs/work/M13-28.md`` decision 3). Pure, no I/O.

Everything here comes from the *shown* settings (``console_settings_policy.shown_settings``), so
what the page does not show is not in it either. Where the credentials go is
``credential_review_policy``.

:data:`TABLES` names every key that a connector of the platform accepts, with what it means here. A
test compares it with the connectors' own parsers, so a new key without a line is red. This package
may not import a connector (ADR 0003), so host and port are read here a second time, as each
connector does it: too much is shown rather than too little, and what cannot be read is an entry
that is not ``understood``, never one that is left out.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any, Final

from brain.core.connector_api import FetchRefused
from brain.core.fetch_policy import normal_host
from brain.operations.address_policy import (
    CONFLUENCE,
    CONFLUENCECLOUD,
    FILES,
    GITHUB,
    JIRA,
    JIRACLOUD,
    LINK,
    READ,
    REFUSED,
    WEB,
    Address,
    cloud_api,
    is_port,
    parsed,
    path_ok,
    shown_text,
    url,
    web_host,
)

MAX_ADDRESSES: Final = 500
SETTINGS: Final = "settings"
SMB_PORT: Final = 445

ALL_PUBLIC: Final = "all_public"
ANONYMOUS_PUBLIC: Final = "anonymous_public"
UNKNOWN_TYPE: Final = "unknown_type"

# What a key means here.
ADDRESS: Final = "address"
ACCESS: Final = "access"
CREDENTIAL: Final = "credential"
OTHER: Final = "other"

TABLES: Final[Mapping[str, Mapping[str, str]]] = MappingProxyType(
    {
        WEB: {
            **dict.fromkeys(("seeds", "sitemaps", "include"), ADDRESS),
            **dict.fromkeys(("exclude", "drop_query_params", "sort_query"), OTHER),
            **dict.fromkeys(("max_depth", "max_pages", "max_query_variants"), OTHER),
            # A robots.txt may name sitemaps anywhere: the connector takes those inside its scope.
            **dict.fromkeys(("use_robots_sitemaps", "max_sitemaps", "batch_pages"), OTHER),
            **dict.fromkeys(("min_delay_seconds", "max_crawl_delay_seconds"), OTHER),
        },
        CONFLUENCE: {
            "base_url": ADDRESS,
            **dict.fromkeys(("token_ref", "password_ref"), CREDENTIAL),
            **dict.fromkeys(("username", "spaces"), OTHER),
        },
        CONFLUENCECLOUD: {
            **dict.fromkeys(("base_url", "api_base_url"), ADDRESS),
            "token_ref": CREDENTIAL,
            **dict.fromkeys(("account", "spaces"), OTHER),
        },
        JIRA: {
            "base_url": ADDRESS,
            **dict.fromkeys(("token_ref", "password_ref"), CREDENTIAL),
            **dict.fromkeys(("username", "projects"), OTHER),
        },
        JIRACLOUD: {
            **dict.fromkeys(("base_url", "api_base_url"), ADDRESS),
            "token_ref": CREDENTIAL,
            **dict.fromkeys(("account", "projects"), OTHER),
        },
        GITHUB: {
            "api_url": ADDRESS,
            "anonymous_public": ACCESS,
            **dict.fromkeys(("token_ref", "private_key_ref"), CREDENTIAL),
            **dict.fromkeys(("app_id", "installation_id", "organisations"), OTHER),
        },
        FILES: {
            **dict.fromkeys(("backend", "base_url", "root"), ADDRESS),
            **dict.fromkeys(("host", "port", "share", "share_path"), ADDRESS),
            **dict.fromkeys(("share_access", "principal_host"), ACCESS),
            **dict.fromkeys(("username_ref", "password_ref"), CREDENTIAL),
            **dict.fromkeys(("name", "page_size", "domain"), OTHER),
        },
    }
)

_GITHUB_API: Final = "https://api.github.com"  # its connector reads Git from the other one
_GITHUB_WEB: Final = "https://github.com"


def _listed(settings: Mapping[str, Any], key: str) -> Iterator[tuple[object, str]]:
    """Each entry of a list, with its place. A value that is no list, or an empty one, is one text,
    since no connector reads an entry from it."""
    value, where = settings.get(key), f"{SETTINGS}.{key}"
    if isinstance(value, list) and value:
        yield from ((entry, f"{where}[{place}]") for place, entry in enumerate(value))
    else:
        yield shown_text(value), where


def _rule(entry: object, where: str) -> Address:
    """A rule of ``include``: a bare host, with ``subdomains``, ``scheme`` and ``port`` or not."""
    if not isinstance(entry, dict):
        return Address(READ, shown_text(entry), where, understood=False)
    written, place = entry.get("host"), f"{where}.host"
    scheme, port, subdomains = entry.get("scheme"), entry.get("port"), entry.get("subdomains")
    try:
        if not isinstance(written, str) or REFUSED.search(written):
            raise FetchRefused("host")
        host = normal_host(web_host(written))
        if "scheme" in entry and scheme not in ("http", "https"):
            raise FetchRefused("scheme")
        if "port" in entry and not is_port(port):
            raise FetchRefused("port")
        if "subdomains" in entry and type(subdomains) is not bool:
            raise FetchRefused("host")
    except FetchRefused:
        shown = shown_text(written) if isinstance(written, str) else shown_text(entry)
        return Address(READ, shown, place, understood=False)
    wide = subdomains is True
    return Address(READ, written, place, scheme=scheme, host=host, port=port, subdomains=wide)


def _web(settings: Mapping[str, Any]) -> Iterator[Address]:
    for key in ("seeds", "sitemaps"):
        if key == "seeds" or settings.get(key, []) != []:  # an empty list says: no sitemaps
            for entry, where in _listed(settings, key):
                if isinstance(entry, dict):
                    yield url(WEB, entry.get("url"), f"{where}.url")
                else:
                    yield Address(READ, shown_text(entry), where, understood=False)
    if "include" in settings:
        yield from (_rule(entry, where) for entry, where in _listed(settings, "include"))


def _base_url(connector_type: str, settings: Mapping[str, Any]) -> Iterator[Address]:
    yield url(connector_type, settings.get("base_url"), f"{SETTINGS}.base_url")


def _cloud(connector_type: str, settings: Mapping[str, Any]) -> Iterator[Address]:
    """The platform reads from ``api_base_url`` when the key is there, whatever it holds;
    ``base_url`` is then only the link that readers see."""
    given = "api_base_url" in settings
    if given:
        where = f"{SETTINGS}.api_base_url"
        yield cloud_api(connector_type, settings["api_base_url"], where)
    use = LINK if given else READ
    yield url(connector_type, settings.get("base_url"), f"{SETTINGS}.base_url", use)


def _github(settings: Mapping[str, Any]) -> Iterator[Address]:
    found = url(GITHUB, settings.get("api_url"), f"{SETTINGS}.api_url")
    yield found
    if found.written == _GITHUB_API:
        scheme, host, port = parsed(GITHUB, _GITHUB_WEB)
        yield replace(found, scheme=scheme, host=host, port=port)


def _share(settings: Mapping[str, Any]) -> Iterator[Address]:
    backend = settings.get("backend")
    if backend == "local":
        root, where = settings.get("root"), f"{SETTINGS}.root"
        if isinstance(root, str) and path_ok(root, absolute=True):
            yield Address(READ, root, where, scheme="file", path=root)
        else:
            yield Address(READ, shown_text(root), where, understood=False)
    elif backend == "smb":
        yield _smb(settings)
    else:
        yield Address(READ, shown_text(backend), f"{SETTINGS}.backend", understood=False)
    yield url(FILES, settings.get("base_url"), f"{SETTINGS}.base_url", LINK)


def _smb(settings: Mapping[str, Any]) -> Address:
    """The host, or the first of its four settings that cannot be read."""
    host, port = settings.get("host"), settings.get("port", SMB_PORT)
    share, inner = settings.get("share"), settings.get("share_path")
    try:  # an IPv6 literal has no brackets there
        literal = isinstance(host, str) and ":" in host
        name = normal_host(f"[{host}]" if literal else host) if isinstance(host, str) else None
    except FetchRefused:
        name = None
    for key, value, fine in (
        ("host", host, name is not None),
        ("port", port, is_port(port)),
        ("share", share, path_ok(share, absolute=False) and "/" not in str(share)),
        ("share_path", inner, "share_path" not in settings or path_ok(inner, absolute=False)),
    ):
        if not fine:
            return Address(READ, shown_text(value), f"{SETTINGS}.{key}", understood=False)
    path = share if inner is None else f"{share}/{inner}"
    where = f"{SETTINGS}.host"
    return Address(READ, shown_text(host), where, scheme="smb", host=name, port=port, path=path)


def _entries(connector_type: str, settings: Mapping[str, Any]) -> Iterator[Address]:
    if connector_type == WEB:
        return _web(settings)
    if connector_type in (CONFLUENCE, JIRA):
        return _base_url(connector_type, settings)
    if connector_type in (CONFLUENCECLOUD, JIRACLOUD):
        return _cloud(connector_type, settings)
    if connector_type == GITHUB:
        return _github(settings)
    return _share(settings) if connector_type == FILES else iter(())


def _order(address: Address) -> tuple[Any, ...]:
    """What was not understood first, in its own order; then what is read, by host; then links."""
    if not address.understood:
        return (0,)
    place = (address.host or "", address.scheme or "", address.port or 0)
    return (1 if address.use == READ else 2, *place, address.subdomains, address.path or "")


def addresses(connector_type: str, settings: Mapping[str, Any]) -> list[Address]:
    """Every place of the shown ``settings``, each once, with the first text as it is written. Two
    texts that are not understood are two entries."""
    found: dict[object, Address] = {}
    for each in _entries(connector_type, settings):
        key = (each.use, *each.origin, each.path, None if each.understood else each.written)
        first = found.get(key)
        found[key] = each if first is None else replace(first, count=first.count + 1)
    return sorted(found.values(), key=_order)


def access(connector_type: str, settings: Mapping[str, Any]) -> list[dict[str, str | None]]:
    """The settings that say who may see the content."""

    def given(code: str) -> dict[str, str | None]:
        return {"code": code, "where": f"{SETTINGS}.{code}"}

    if connector_type not in TABLES:
        return [{"code": UNKNOWN_TYPE, "where": None}]
    if connector_type == WEB:
        return [{"code": ALL_PUBLIC, "where": None}]
    if connector_type == GITHUB:
        return [given(ANONYMOUS_PUBLIC)] if settings.get(ANONYMOUS_PUBLIC) is True else []
    keys: Iterable[str] = ("share_access", "principal_host") if connector_type == FILES else ()
    return [given(key) for key in keys if key in settings]
