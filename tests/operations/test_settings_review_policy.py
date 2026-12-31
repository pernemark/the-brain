"""From where a source reads and who sees it, against the connectors' own parsers
(``docs/work/M13-28.md`` decision 3 and criterion 4). Pure, no service. Synthetic names only."""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from encodings import idna
from typing import Any
from urllib.parse import urlsplit

import pytest

from brain.connectors.confluence import config as confluence
from brain.connectors.confluencecloud import config as confluencecloud
from brain.connectors.files import config_policy as files
from brain.connectors.github import sync_config_policy as github
from brain.connectors.jira import config as jira
from brain.connectors.jiracloud import config as jiracloud
from brain.connectors.web import config_policy as crawl
from brain.connectors.web import connector_config_policy as web
from brain.connectors.web import site_config_policy as site
from brain.connectors.web.url_policy import WebUrl
from brain.core.connector_api import FetchRefused
from brain.core.fetch_policy import parse_origin
from brain.operations.address_policy import Address
from brain.operations.settings_review_policy import (
    CREDENTIAL,
    MAX_ADDRESSES,
    TABLES,
    access,
    addresses,
)
from brain.worker.connectors import CONNECTORS
from tests.console.review_check import review
from tests.operations.reading_support import codec_lengths

Place = tuple[str | None, str | None, int | None, bool]
SITE = "https://docs.example.org/"
SMB = {
    "backend": "smb",
    "host": "files.example.org",
    "share": "team",
    "username_ref": "smb_user",
    "password_ref": "smb_password",
    "base_url": "https://files.example.org/browse/",
}
LOCAL = {"backend": "local", "root": "/srv/share", "base_url": "https://files.example.org/"}
GITHUB = {
    "api_url": "https://api.github.com",
    "token_ref": "github_token",
    "anonymous_public": False,
    "organisations": [{"login": "example", "id": 1}],
}


def origin_of(text: str) -> Place:
    parts = urlsplit(text)
    assert parts.hostname is not None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return parts.scheme, host, parts.port or {"http": 80, "https": 443}[parts.scheme], False


def fetched(place: Place) -> bool:
    scheme, host, port, _ = place
    try:
        return parse_origin(f"{scheme}://{host}:{port}") is not None
    except FetchRefused:
        return False


def _web_url(url: WebUrl) -> Place:
    return url.scheme, url.host, url.effective_port, False


def by_web(settings: dict[str, Any]) -> set[Place]:
    """All that the parsed settings let the connector ask for. Without ``include`` the scope is
    made from the seeds."""
    parsed = web.parse_web_config(settings)
    places = {_web_url(url) for url in (*parsed.crawl.seeds, *parsed.site.sitemaps)}
    rules = {(r.scheme, r.host, r.port, r.subdomains) for r in parsed.crawl.scope.include}
    if "include" in settings:
        return places | rules
    assert {rule[1] for rule in rules} == {place[1] for place in places}
    return places


def by_base(parse: Callable[[Any], Any]) -> Callable[[dict[str, Any]], set[Place]]:
    return lambda settings: {origin_of(parse(settings).base_url)}


def by_github(settings: dict[str, Any]) -> set[Place]:
    parsed = github.parse_settings(settings)
    return {origin_of(parsed.api.origin), origin_of(parsed.web_origin)}


PLACES: dict[str, Callable[[dict[str, Any]], set[Place]]] = {
    "web": by_web,
    "confluence": by_base(confluence.parse_config),
    "jira": by_base(jira.parse_config),
    "jiracloud": lambda settings: {origin_of(jiracloud.parse_config(settings).origin)},
    "confluencecloud": lambda settings: {
        origin_of(confluencecloud.parse_config(settings).api_origin)
    },
    "github": by_github,
}
ACCEPTED: dict[str, Callable[[str], dict[str, Any]]] = {
    "web": lambda text: {"seeds": [{"url": text}]},
    "confluence": lambda text: {"base_url": text, "token_ref": "t", "spaces": [{"key": "ENG"}]},
    "jira": lambda text: {"base_url": text, "token_ref": "t", "projects": [{"key": "OPS"}]},
    "jiracloud": lambda text: {
        "base_url": text,
        "account": "bot@example.org",
        "token_ref": "t",
        "projects": [{"key": "OPS"}],
    },
    "confluencecloud": lambda text: {
        "base_url": text,
        "account": "bot@example.org",
        "token_ref": "t",
        "spaces": [{"key": "ENG"}],
    },
    "github": lambda text: {**GITHUB, "api_url": text},
}


def shown(kind: str, settings: dict[str, Any]) -> set[Place]:
    found = addresses(kind, settings)
    assert all(each.understood for each in found), [each.as_dict() for each in found]
    return {each.origin for each in found if each.use == "read"}


def one(kind: str, settings: dict[str, Any]) -> Address:
    (found,) = addresses(kind, settings)
    return found


def seed(text: object) -> Address:
    return one("web", {"seeds": [{"url": text}]})


# --- the tables against the parsers ---------------------------------------------------------------


def test_every_key_of_every_connector_has_a_line() -> None:
    keys = {
        "web": {*crawl.KEYS, *site.SITE_KEYS, *web.CONNECTOR_KEYS},
        "confluence": set(confluence.KEYS),
        "jira": set(jira.KEYS),
        "jiracloud": {*jiracloud.KEYS, jiracloud.OPTIONAL},
        "confluencecloud": {*confluencecloud.KEYS, confluencecloud.OPTIONAL_KEY},
        "github": set(github.KEYS),
        "files": {key for each in files.KEYS.values() for key in each},
    }
    assert set(TABLES) == {kind for kind, _ in CONNECTORS}
    assert {kind: set(table) for kind, table in TABLES.items()} == keys
    for table in TABLES.values():
        named = {key for key, meaning in table.items() if meaning == CREDENTIAL}
        assert named == {key for key in table if key.endswith("_ref")}


E40 = ("\u00e9" * 40).encode("idna").decode()
CJK = "".join(chr(0x4E00 + place) for place in range(2_600))


def in_web(key: str, host: str) -> dict[str, Any]:
    """Settings with ``host`` in one of the three places where the web connector reads one."""
    url = {"url": f"https://{host}/"}
    settings: dict[str, Any] = {"seeds": [{"url": SITE}]}
    settings[key] = [*settings.get(key, []), {"host": host} if key == "include" else url]
    if key == "include":  # the seed has to be inside the rules
        settings[key].append({"host": "docs.example.org"})
    return settings


@pytest.mark.parametrize("key", ["seeds", "sitemaps", "include"])
@pytest.mark.parametrize(
    "host",
    [
        CJK,
        CJK * 8,
        CJK[:64],
        f"a.{CJK}.example.org",
        f"{CJK}\uff0eexample.org",
        "\u00ad" * 100 + CJK[:64],
        "\ufdfa" * 4,  # each becomes 18 characters
    ],
    ids=["long", "over the bound", "64", "inner", "full-width dot", "soft hyphens", "expands"],
)
def test_a_label_that_is_too_long_never_reaches_punycode(
    key: str, host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lengths = codec_lengths(monkeypatch)
    assert [each.understood for each in addresses("web", in_web(key, host))].count(False) == 1
    assert max(lengths, default=0) <= 63


@pytest.mark.parametrize("key", ["seeds", "include"])
@pytest.mark.parametrize("host", ["\ufdfa" * 4, "0" + "\ufdfa" * 2_600], ids=["72", "46 800"])
def test_a_label_that_grows_is_measured_before_nameprep_walks_it(
    key: str, host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One character becomes 18, and nameprep looks at each of them in Python. How much a client
    can have that way is bounded by the size of the settings alone."""
    prepared: list[str] = []
    real = idna.nameprep

    def noted(label: str) -> str:
        prepared.append(label)
        return real(label)

    monkeypatch.setattr(idna, "nameprep", noted)
    assert [each.understood for each in addresses("web", in_web(key, host))].count(False) == 1
    assert prepared == []


@pytest.mark.parametrize("key", ["seeds", "include"])
@pytest.mark.parametrize(
    ("host", "name"),
    [
        ("b\u00fccher" + "\u00ad" * 400 + ".example.org", "xn--bcher-kva.example.org"),
        ("\u200b" * 400 + "help.example.org", "help.example.org"),
        ("\uff41" * 63 + ".example.org", "a" * 63 + ".example.org"),
        (
            "\u00e9" * 40 + "\u3002" + "\u00e9" * 40 + "\uff0eexample.org",
            f"{E40}.{E40}.example.org",
        ),
        ("e\u0301" * 40 + ".example.org", f"{E40}.example.org"),
    ],
    ids=["soft hyphens", "zero width", "full width", "ideographic dots", "composed"],
)
def test_a_label_that_becomes_short_is_understood_as_the_connector_does(
    key: str, host: str, name: str
) -> None:
    settings = in_web(key, host)
    assert by_web(settings) == shown("web", settings)
    assert name in {place[1] for place in shown("web", settings)}


@pytest.mark.parametrize("key", ["seeds", "include"])
@pytest.mark.parametrize(
    ("host", "name"),
    [
        ("b\u00fccher" + "\u00ad" * 900 + ".example.org", "xn--bcher-kva.example.org"),
        ("\u200b" * 900 + "help.example.org", "help.example.org"),
    ],
    ids=["soft hyphens", "zero width"],
)
def test_a_host_of_over_512_characters_is_shown_though_the_connector_refuses_it(
    key: str, host: str, name: str
) -> None:
    """``docs/work/M12-90.md``, amendment 6: the settings are refused before anything is read."""
    settings = in_web(key, host)
    with pytest.raises(crawl.WebConfigError):
        web.parse_web_config(settings)
    assert name in {place[1] for place in shown("web", settings)}


SCHEMES = ("https", "http", "HTTPS", "ftp")
HOSTS = (
    "wiki.example.org",
    "WIKI.Example.ORG",
    "wiki.example.org.",
    "wiki.example.org..",
    "b\u00fccher.example.org",
    "xn--bcher-kva.example.org",
    "wi\u200bki.example.org",
    "wik\u0456.example.org",
    "wiki.example.org\uff0fx",
    "wiki.example.org\u2100",
    "192.0.2.7",
    "0xC0000207",
    "192.0.2",
    "[2001:DB8::1]",
    "[2001:db8::1%25eth0]",
    "someone@wiki.example.org",
    "wiki.example.org\\x",
    "wiki example.org",
    "%77iki.example.org",
    "",
)
PORTS = ("", ":", ":443", ":0443", ":00080", ":8443", ":65536", ":0", ":x", ":\u0664\u0664\u0663")
ENDS = ("", "/", "/a b", "/\u00e4", "?q=@", "#@x", "/x@y:z", "/https://other.example.org/")
AROUND = (("", ""), (" ", ""), ("\t", "\r\n"), ("\x0b", ""), ("\u00a0", ""), ("", "\u2028"))


@pytest.mark.parametrize("kind", sorted(PLACES))
def test_what_the_connector_accepts_is_shown_as_the_connector_reads_it(kind: str) -> None:
    """Every text of a large product: no address that the connector accepts is not understood, or
    has another scheme, host or port. What the connector takes and the platform's fetcher refuses
    (``0xC0000207``) is never asked for, and is not understood."""
    taken, never = 0, set()
    for scheme, host, port, end, (before, after) in itertools.product(
        SCHEMES, HOSTS, PORTS, ENDS, AROUND
    ):
        settings = ACCEPTED[kind](f"{before}{scheme}://{host}{port}{end}{after}")
        try:
            wanted = PLACES[kind](settings)
        except Exception:
            continue
        if not all(fetched(place) for place in wanted):
            assert not one(kind, settings).understood
            never.add(host)
            continue
        taken += 1
        assert shown(kind, settings) == wanted, settings
    assert (
        taken
        >= {
            "web": 500,
            "confluence": 10,
            "jira": 10,
            "jiracloud": 4,
            "confluencecloud": 4,
            "github": 2,
        }[kind]
    )
    literal = kind in ("confluence", "confluencecloud", "jira", "jiracloud")
    assert never == ({"0xC0000207", "192.0.2"} if literal else set())


@pytest.mark.parametrize(
    "rules",
    [
        [{"host": "docs.example.org"}, {"host": "other.example.org"}],
        [{"host": "docs.example.org"}, {"host": "example.net", "subdomains": True}],
        [{"host": "docs.example.org"}, {"host": "Example.NET.", "scheme": "http", "port": 8080}],
        [{"host": "docs.example.org", "path_prefix": "/a"}, {"host": "[2001:DB8::1]"}],
        [{"host": "example.org", "subdomains": True}, {"host": "b\u00fccher.example.net"}],
        [{"host": "docs.example.org"}, {"host": "192.0.2.7", "port": 1, "subdomains": False}],
    ],
)
def test_the_rules_that_widen_a_site_are_shown(rules: list[dict[str, Any]]) -> None:
    settings: dict[str, Any] = {"seeds": [{"url": SITE + "a/"}], "include": rules}
    settings["sitemaps"] = [{"url": "https://docs.example.org:443/a/sitemap.xml"}]
    assert shown("web", settings) == by_web(settings)


def test_a_rule_says_what_it_leaves_open() -> None:
    settings = {"seeds": [{"url": SITE}], "include": [{"host": "Example.net", "subdomains": True}]}
    assert [each.as_dict() for each in addresses("web", settings)][1] == {
        "use": "read",
        "understood": True,
        "scheme": None,
        "host": "example.net",
        "port": None,
        "subdomains": True,
        "path": None,
        "written": "Example.net",
        "written_cut": False,
        "where": "settings.include[0].host",
        "count": 1,
    }


def test_github_reads_git_from_another_host_than_its_api() -> None:
    found = addresses("github", GITHUB)
    assert [each.host for each in found] == ["api.github.com", "github.com"]
    assert {each.where for each in found} == {"settings.api_url"}
    own = {**GITHUB, "api_url": "https://github.example.org/api/v3"}
    assert shown("github", own) == by_github(own) == {("https", "github.example.org", 443, False)}


@pytest.mark.parametrize(
    ("changed", "host", "port", "path"),
    [
        ({}, "files.example.org", 445, "team"),
        ({"port": 1445, "share_path": "a/b"}, "files.example.org", 1445, "team/a/b"),
        ({"host": "192.0.2.7"}, "192.0.2.7", 445, "team"),
        ({"host": "2001:db8::1"}, "[2001:db8::1]", 445, "team"),
    ],
)
def test_a_share_has_its_host_and_its_place(
    changed: dict[str, Any], host: str, port: int, path: str
) -> None:
    settings = {**SMB, **changed}
    parsed = files.parse(settings).smb
    assert parsed is not None
    assert (parsed.host, parsed.port) == (host.strip("[]"), port)
    assert "/".join((parsed.share, *parsed.share_path)) == path
    read, link = addresses("files", settings)
    assert (read.scheme, read.host, read.port, read.path) == ("smb", host, port, path)
    assert (read.use, link.use, link.host) == ("read", "link", "files.example.org")


def test_a_local_share_has_its_root() -> None:
    assert files.parse(LOCAL).root == "/srv/share"
    read, link = addresses("files", LOCAL)
    assert (read.scheme, read.host, read.port, read.path) == ("file", None, None, "/srv/share")
    assert (read.written, read.where) == ("/srv/share", "settings.root")
    assert (link.use, link.understood, link.port) == ("link", True, 443)


# --- how a place is shown -------------------------------------------------------------------------


def test_a_host_that_only_looks_like_the_known_one_is_another() -> None:
    known, other = seed("https://wiki.example.org/"), seed("https://wik\u0456.example.org/")
    assert known.host == "wiki.example.org"
    assert other.host is not None
    assert other.host.startswith("xn--wik-")
    assert other.written == "https://wik\u0456.example.org/"
    assert seed("https://wi\u200bki.example.org/").host == "wiki.example.org"


def test_one_origin_in_many_places_is_one_entry() -> None:
    settings = {"seeds": [{"url": f"{SITE}{place}"} for place in range(50)]}
    found = one("web", settings)
    assert (found.count, found.written, found.where) == (50, f"{SITE}0", "settings.seeds[0].url")


def test_the_most_that_a_site_can_have_is_shown_whole() -> None:
    settings = {
        "seeds": [{"url": f"https://a{n}.example.org/"} for n in range(100)],
        "sitemaps": [{"url": f"https://a{n}.example.org:443/map"} for n in range(100)],
        "include": [
            {"host": f"a{n}.example.org", "port": 443, "scheme": "https"} for n in range(200)
        ],
    }
    found = addresses("web", settings)
    assert {each.origin for each in found} == by_web(settings)
    assert len(found) == 200 < MAX_ADDRESSES
    apart = {
        "seeds": settings["seeds"],
        "sitemaps": [{"url": f"http://a{n}.example.org/map"} for n in range(100)],
        "include": [{"host": f"a{n}.example.org"} for n in range(200)],
    }
    assert {each.origin for each in addresses("web", apart)} == by_web(apart)
    assert len(addresses("web", apart)) == 400 < MAX_ADDRESSES


def test_a_long_text_is_cut_and_says_so() -> None:
    full, long = SITE.ljust(2_048, "a"), SITE.ljust(2_049, "a")
    assert (seed(full).as_dict()["written"], seed(full).as_dict()["written_cut"]) == (full, False)
    assert (seed(long).as_dict()["written"], seed(long).as_dict()["written_cut"]) == (full, True)
    assert seed(long).host == "docs.example.org"


# --- what cannot be read --------------------------------------------------------------------------

BAD = [
    "https://someone@wiki.example.org/",
    "https://wiki.example.org\\@other.example.org/",
    "https://wiki.example.org/a\\b",
    "https://wiki.example.org/a\nb",
    "https://wiki.example.org/\x7f",
    "https://wiki.example.org/\x85",
    "//wiki.example.org/",
    "/docs",
    "wiki.example.org",
    "ftp://wiki.example.org/",
    "https:///x",
    "https://wiki.example.org:99999/",
    "",
    17,
    True,
    1.5,
    None,
    ["https://wiki.example.org/"],
    {"url": "https://wiki.example.org/"},
]


@pytest.mark.parametrize("value", BAD, ids=repr)
def test_what_is_no_address_is_not_understood_and_first(value: object) -> None:
    settings = {"seeds": [{"url": SITE}, {"url": value}]}
    first, second = addresses("web", settings)
    assert (first.understood, first.where) == (False, "settings.seeds[1].url")
    assert (first.scheme, first.host, first.port, first.path) == (None, None, None, None)
    text = value if isinstance(value, str) or value is None else json.dumps(value)
    assert first.written.replace(" ", "") == (text or "").replace(" ", "")
    assert second.host == "docs.example.org"
    for kind in ("confluence", "confluencecloud", "jira", "jiracloud"):
        assert not one(kind, {"base_url": value}).understood


@pytest.mark.parametrize(
    ("kind", "settings", "where", "written"),
    [
        ("web", {}, "seeds", ""),
        ("web", {"seeds": []}, "seeds", "[]"),
        ("web", {"seeds": SITE}, "seeds", SITE),
        ("web", {"seeds": [SITE]}, "seeds[0]", SITE),
        ("web", {"seeds": [{}]}, "seeds[0].url", ""),
        ("web", {"seeds": [[]]}, "seeds[0]", "[]"),
        ("web", {"seeds": [{"url": SITE}], "sitemaps": [[]]}, "sitemaps[0]", "[]"),
        ("web", {"seeds": [{"url": SITE}], "sitemaps": [None]}, "sitemaps[0]", ""),
        ("web", {"seeds": [{"url": SITE}], "sitemaps": {}}, "sitemaps", "{}"),
        ("web", {"seeds": {"url": "x"}}, "seeds", '{"url":"x"}'),
        ("web", {"seeds": [{"url": SITE}], "include": {"host": "x"}}, "include", '{"host":"x"}'),
        ("web", {"seeds": [{"url": SITE}], "include": []}, "include", "[]"),
        ("confluence", {}, "base_url", ""),
        ("confluence", {"base_url": "null"}, "base_url", "null"),
        ("jira", {}, "base_url", ""),
        ("github", {}, "api_url", ""),
        ("files", {"base_url": SITE}, "backend", ""),
        ("files", {**LOCAL, "backend": "nfs"}, "backend", "nfs"),
        ("files", {**LOCAL, "root": "/srv/../etc"}, "root", "/srv/../etc"),
        ("files", {**LOCAL, "root": "srv"}, "root", "srv"),
        ("files", {**LOCAL, "root": "/srv/a\u0007"}, "root", "/srv/a\u0007"),
        ("files", {**SMB, "host": "a@b"}, "host", "a@b"),
        ("files", {**SMB, "host": 7}, "host", "7"),
        ("files", {**SMB, "port": 0}, "port", "0"),
        ("files", {**SMB, "port": True}, "port", "true"),
        ("files", {**SMB, "share": "a/b"}, "share", "a/b"),
        ("files", {**SMB, "share": None}, "share", ""),
        ("files", {**SMB, "share_path": "../b"}, "share_path", "../b"),
        ("files", {**SMB, "share_path": None}, "share_path", ""),
        ("files", {**LOCAL, "base_url": "files"}, "base_url", "files"),
    ],
)
def test_a_place_that_is_missing_or_wrong_says_where(
    kind: str, settings: dict[str, Any], where: str, written: str
) -> None:
    found = addresses(kind, settings)
    assert [(each.where, each.written) for each in found if not each.understood] == [
        (f"settings.{where}", written)
    ]
    assert not found[0].understood


@pytest.mark.parametrize(
    "rule",
    [
        "docs.example.org",
        {},
        {"host": "https://docs.example.org"},
        {"host": "a\u0000b.example.org"},
        {"host": "docs.example.org", "scheme": "ftp"},
        {"host": "docs.example.org", "scheme": None},
        {"host": "docs.example.org", "port": "443"},
        {"host": "docs.example.org", "port": None},
        {"host": "\u00ad" * 4_096 + "docs.example.org"},  # more bytes than the connector reads
        {"host": "docs.example.org", "subdomains": 1},
        {"host": "docs.example.org", "subdomains": 1.0},
        {"host": "docs.example.org", "subdomains": 0.0},
        {"host": "docs.example.org", "subdomains": None},
    ],
    ids=lambda rule: repr(rule)[:60],
)
def test_a_rule_that_cannot_be_read_is_not_understood(rule: object) -> None:
    settings = {"seeds": [{"url": SITE}], "include": [rule]}
    found = addresses("web", settings)[0]
    assert not found.understood
    assert found.where.startswith("settings.include[0]")


def test_no_sitemaps_is_no_entry() -> None:
    settings = {"seeds": [{"url": SITE}], "sitemaps": []}
    assert by_web(settings) == shown("web", settings) == {("https", "docs.example.org", 443, False)}


def test_two_texts_that_are_not_understood_are_two_entries() -> None:
    settings = {"seeds": [{"url": "a"}, {"url": "b"}, {"url": "a"}]}
    assert [(each.written, each.count) for each in addresses("web", settings)] == [
        ("a", 2),
        ("b", 1),
    ]


def test_the_order_is_unread_then_read_by_host_then_links() -> None:
    settings = {
        "seeds": [{"url": f"https://{host}.example.org/"} for host in ("c", "a")] + [{"url": 1}]
    }
    assert [each.host for each in addresses("web", settings)] == [
        None,
        "a.example.org",
        "c.example.org",
    ]
    assert [each.use for each in addresses("files", SMB)] == ["read", "link"]


def test_no_part_of_an_address_is_in_its_repr() -> None:
    assert "docs.example.org" not in repr(seed(SITE)) + str(seed(SITE))


# --- who sees it ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "settings", "codes"),
    [
        ("web", {}, [("all_public", None)]),
        ("github", GITHUB, []),
        (
            "github",
            {**GITHUB, "anonymous_public": True},
            [("anonymous_public", "settings.anonymous_public")],
        ),
        ("confluence", {}, []),
        ("jira", {}, []),
        ("files", LOCAL, []),
        (
            "files",
            {**SMB, "share_access": ["S-1-1-0"], "principal_host": "files"},
            [
                ("share_access", "settings.share_access"),
                ("principal_host", "settings.principal_host"),
            ],
        ),
        ("future", {"base_url": SITE}, [("unknown_type", None)]),
    ],
)
def test_who_sees_the_content(
    kind: str, settings: dict[str, Any], codes: list[tuple[str, str | None]]
) -> None:
    assert [(each["code"], each["where"]) for each in access(kind, settings)] == codes


def test_the_look_at_a_jira_with_a_password_never_holds_the_user_name() -> None:
    """M06-17 criterion 5: the host is what is looked at; the user name is not in it."""
    settings = {
        "base_url": SITE,
        "username": "JIRA-CANARY-200",
        "password_ref": "jira_password",
        "projects": [{"key": "OPS"}],
    }
    assert jira.parse_config(settings).username == "JIRA-CANARY-200"
    found = [each.as_dict() for each in addresses("jira", settings)]
    assert [(each["host"], each["where"]) for each in found] == [
        ("docs.example.org", "settings.base_url")
    ]
    assert access("jira", settings) == []
    assert "CANARY" not in json.dumps([found, access("jira", settings)])


def test_the_look_at_a_confluence_with_a_password_never_holds_the_user_name() -> None:
    """M06-18: the host is what is looked at; the user name is not in it."""
    settings = {
        "base_url": SITE,
        "username": "CONF-CANARY-200",
        "password_ref": "confluence_password",
        "spaces": [{"key": "OPS"}],
    }
    assert confluence.parse_config(settings).username == "CONF-CANARY-200"
    found = [each.as_dict() for each in addresses("confluence", settings)]
    assert [(each["host"], each["where"]) for each in found] == [
        ("docs.example.org", "settings.base_url")
    ]
    assert access("confluence", settings) == []
    assert "CANARY" not in json.dumps([found, access("confluence", settings)])


@pytest.mark.parametrize("kind", [*sorted(TABLES), "future"])
@pytest.mark.parametrize("value", [None, 0, "", [], {}, [[]], {"url": []}], ids=json.dumps)
def test_settings_of_any_form_give_a_look_that_keeps_to_the_contract(
    kind: str, value: object
) -> None:
    settings = dict.fromkeys(TABLES.get(kind, {"seeds": ""}), value)
    found = {
        "addresses": [each.as_dict() for each in addresses(kind, settings)],
        "more": 0,
        "access": access(kind, settings),
        "credentials": [],
        "credentials_more": 0,
    }
    assert review(found) == []
