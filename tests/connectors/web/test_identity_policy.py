"""Criterion 12: ids, links, paths, collections, revisions and change keys (table D)."""

import hashlib

import pytest

from brain.connectors.web import identity_policy
from brain.connectors.web.identity_policy import (
    canonical_link,
    change_key,
    collection_of,
    external_id,
    item_path,
    revision_of,
)
from brain.connectors.web.url_policy import QueryRule, QueryRules, Refused, WebUrl, normalise
from brain.core import connector_api, connector_fields


def url(raw: str, query: QueryRules = QueryRules()) -> WebUrl:  # noqa: B008
    result = normalise(raw, query=query)
    assert isinstance(result, WebUrl), raw[:80]
    return result


TABLE_D = [
    ("https://site.test/", "site.test"),
    ("https://site.test/docs/", "site.test/docs"),
    ("https://site.test/docs", "site.test/docs"),
    ("http://site.test:8080/a/b.html", "site.test_8080/a/b.html"),
    ("https://c.test/x", "c.test/x"),
    ("https://c/x", "c/x"),
    ("https://site.test/a//b", "site.test/a/_/b"),
    ("https://site.test/.../x", "site.test/%2E%2E%2E/x"),
    ("https://site.test/s?q=a/b&x=1", "site.test/s?q=a%2Fb&x=1"),
    ("https://site.test/?q=1", "site.test?q=1"),
    ("https://[2001:db8::1]/x", "[2001:db8::1]/x"),
    ("https://site.test/a/b/", "site.test/a/b"),
    ("https://site.test//", "site.test/_"),
    ("https://site.test/....", "site.test/%2E%2E%2E%2E"),
    ("https://site.test/a.b/..c", "site.test/a.b/..c"),
    ("https://site.test/%C3%A4/%20", "site.test/%C3%A4/%20"),
    ("https://[2001:db8::1]:8443/x", "[2001:db8::1]_8443/x"),
    ("https://site.test:80/", "site.test_80"),
    ("https://xn--bcher-kva.test/", "xn--bcher-kva.test"),
    ("https://site.test/x?a=1/2/3", "site.test/x?a=1%2F2%2F3"),
]


@pytest.mark.parametrize(("raw", "path"), TABLE_D)
def test_table_d(raw: str, path: str) -> None:
    assert item_path(url(raw)) == path
    connector_fields.path(path)  # the contract accepts it


def test_a_drive_letter_host_never_forms_a_drive_path() -> None:
    assert item_path(url("https://c/x")) == "c/x"
    with pytest.raises(connector_api.InvalidValue):
        connector_fields.path("c:/x")


def test_external_id_and_canonical_link_are_the_normal_text() -> None:
    page = url("HTTPS://Site.TEST:443/a/./b?x=1#f")
    assert external_id(page) == canonical_link(page) == "https://site.test/a/b?x=1"
    assert external_id(url("https://site.test/a")) != external_id(url("https://site.test/a/"))


def test_external_id_is_injective() -> None:
    texts = [
        "https://site.test/",
        "http://site.test/",
        "https://site.test:8080/",
        "https://site.test/a",
        "https://site.test/a/",
        "https://site.test/a?b=1",
        "https://www.site.test/a",
    ]
    urls = [url(t) for t in texts]
    assert len({external_id(u) for u in urls}) == len(urls)
    assert all((u == v) == (external_id(u) == external_id(v)) for u in urls for v in urls)


def test_urls_that_differ_only_in_case_have_different_ids() -> None:
    pairs = [
        ("https://site.test/Docs", "https://site.test/docs"),
        ("https://site.test/a?v=ABC", "https://site.test/a?v=abc"),
        ("https://site.test/a?K=1", "https://site.test/a?k=1"),
    ]
    for left, right in pairs:
        one, two = url(left), url(right)
        assert external_id(one) == left
        assert external_id(two) == right
        assert canonical_link(one) == left
        assert canonical_link(two) == right
        assert external_id(one) != external_id(two)
        assert canonical_link(one) != canonical_link(two)
        assert item_path(one) != item_path(two)
    assert external_id(url("https://SITE.test/Docs")) == "https://site.test/Docs"


def test_changing_the_query_settings_changes_ids() -> None:
    raw = "https://site.test/a?utm_x=1&b=2&a=1"
    plain = external_id(url(raw))
    dropped = external_id(url(raw, QueryRules((QueryRule("prefix", "utm_"),))))
    sorted_ = external_id(url(raw, QueryRules(sort=True)))
    assert len({plain, dropped, sorted_}) == 3


def test_collection_is_the_origin() -> None:
    assert collection_of(url("https://site.test/a/b?x=1")) == (
        "https://site.test",
        "https://site.test",
    )
    assert collection_of(url("http://site.test:8080/")) == (
        "http://site.test:8080",
        "http://site.test:8080",
    )
    assert collection_of(url("https://[2001:db8::1]:8443/")) == (
        "https://[2001:db8::1]:8443",
        "https://[2001:db8::1]:8443",
    )
    assert collection_of(url("https://site.test:443/")) == collection_of(url("https://site.test/z"))
    assert collection_of(url("http://site.test/")) != collection_of(url("https://site.test/"))


def test_revision_of_is_a_content_hash() -> None:
    assert revision_of(b"") == "sha256:" + hashlib.sha256(b"").hexdigest()
    assert (
        revision_of(b"abc")
        == "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    assert revision_of(b"a") != revision_of(b"b")
    for bad in ("abc", bytearray(b"x"), None, memoryview(b"x")):
        with pytest.raises(connector_api.InvalidValue):
            revision_of(bad)  # type: ignore[arg-type]


def test_change_key() -> None:
    ident = external_id(url("https://site.test/p"))
    rev_a, rev_b = revision_of(b"A"), revision_of(b"B")
    keys = [
        change_key("added", ident, rev_a, 1),
        change_key("changed", ident, rev_b, 2),
        change_key("changed", ident, rev_a, 3),
    ]
    assert len(set(keys)) == 3
    assert keys == [
        change_key("added", ident, rev_a, 1),
        change_key("changed", ident, rev_b, 2),
        change_key("changed", ident, rev_a, 3),
    ]
    expected = "web:" + hashlib.sha256(f"added\x00{ident}\x00{rev_a}\x001".encode()).hexdigest()
    assert keys[0] == expected
    assert not keys[0].startswith(connector_api.REFUSED_PREFIX)
    # every part counts
    base = change_key("changed", ident, rev_a, 3)
    assert change_key("added", ident, rev_a, 3) != base
    assert change_key("changed", ident + "x", rev_a, 3) != base
    assert change_key("changed", ident, rev_b, 3) != base
    assert change_key("changed", ident, rev_a, 4) != base
    assert change_key("deleted", ident, "", 3) != change_key("deleted", ident, "", 4)


def test_change_key_boundaries_cannot_be_forged() -> None:
    assert change_key("changed", "a", "b", 1) != change_key("changed", "ab", "", 1)
    assert change_key("changed", "a", "b1", 2) != change_key("changed", "a", "b", 12)


@pytest.mark.parametrize(
    "args",
    [
        ("other", "id", "rev", 1),
        (None, "id", "rev", 1),
        ("added", "id", "rev", -1),
        ("added", "id", "rev", True),
        ("added", "id", "rev", "1"),
        ("added", "id", "rev", 1.0),
        ("added", None, "rev", 1),
        ("added", "id", None, 1),
        ("added", "a\x00b", "rev", 1),
        ("added", "x" * 3000, "rev", 1),
        ("added", "id", "\ud800", 1),
    ],
)
def test_change_key_programming_errors(args: tuple[object, ...]) -> None:
    with pytest.raises(connector_api.InvalidValue):
        change_key(*args)  # type: ignore[arg-type]


def test_every_produced_value_fits_its_bound_and_the_real_constructors(
    generated_urls: list[str],
) -> None:
    checked = 0
    for raw in generated_urls:
        result = normalise(raw)
        if isinstance(result, Refused):
            continue
        ident = external_id(result)
        path = item_path(result)
        coll_id, coll_name = collection_of(result)
        key = change_key("changed", ident, revision_of(raw.encode("utf-8", "replace")), 7)
        connector_fields.path(path)
        assert connector_api.text_ok(path, connector_api.MAX_PATH_BYTES)
        assert connector_api.text_ok(ident, connector_api.MAX_KEY_BYTES)
        assert connector_api.text_ok(key, connector_api.MAX_KEY_BYTES)
        assert connector_api.text_ok(coll_id, connector_api.MAX_KEY_BYTES)
        assert connector_api.text_ok(coll_name, connector_api.MAX_TITLE_BYTES)
        ref = connector_api.ItemRef(ident, path, "sha256:" + "0" * 64)
        connector_api.DiscoveredCollection(coll_id, coll_name)
        connector_api.DiscoveredItem(ref, coll_id, "available")
        connector_api.DiscoveredItem(ref, coll_id, "skipped", "duplicate_content")
        for kind in ("added", "changed", "renamed"):
            connector_api.Change(kind, ident, key, path, "sha256:" + "0" * 64, "t", coll_id)
        connector_api.Change("deleted", ident, key, None, None, None, coll_id)
        checked += 1
    assert checked > 1000


def test_exactly_2048_characters_is_a_valid_external_id() -> None:
    prefix = "https://site.test/"
    page = url(prefix + "a" * (2048 - len(prefix)))
    ident = external_id(page)
    assert len(ident.encode("utf-8")) == connector_api.MAX_KEY_BYTES == 2048
    ref = connector_api.ItemRef(ident, item_path(page), None)
    assert ref.external_id == ident
    assert canonical_link(page) == ident
    connector_fields.canonical_url(canonical_link(page))


def test_a_long_dots_segment_takes_the_digest_path() -> None:
    page = url("https://site.test/" + "." * 2000)
    path = item_path(page)
    assert path == "site.test/~" + hashlib.sha256(external_id(page).encode()).hexdigest()
    connector_fields.path(path)
    port_page = url("http://site.test:8080/" + "." * 2000)
    assert item_path(port_page).startswith("site.test_8080/~")
    # one character under the bound keeps the readable form
    fits = url("https://site.test/" + "a" * 1900)
    assert item_path(fits) == "site.test/" + "a" * 1900
    long_but_readable = url("https://site.test/" + "." * 1000)
    assert len(item_path(long_but_readable)) == len("site.test/") + 3000
    assert item_path(long_but_readable).startswith("site.test/%2E")
    over = url("https://site.test/" + "." * 1400)
    assert item_path(over).startswith("site.test/~")


def test_item_path_length_bound_is_exact() -> None:
    limit = identity_policy.MAX_ITEM_PATH_LENGTH
    dots_that_fit = (limit - len("site.test/")) // 3  # every dot is written as three characters
    fits = url("https://site.test/" + "." * dots_that_fit)
    over = url("https://site.test/" + "." * (dots_that_fit + 1))
    assert len(item_path(fits)) == limit - (limit - len("site.test/")) % 3
    assert item_path(fits).startswith("site.test/%2E")
    assert item_path(over).startswith("site.test/~")


def test_item_path_bound_edges() -> None:
    limit = identity_policy.MAX_ITEM_PATH_LENGTH
    assert limit == 4096

    def build(extra: int) -> WebUrl:
        # 1361 dots are written as 4083 characters; "site.test/" and "/" add 11 more
        return url("https://site.test/" + "." * 1361 + "/" + "a" * extra)

    for extra, readable in ((1, True), (2, True), (3, False)):
        path = item_path(build(extra))
        assert len(path) == 4094 + extra or not readable
        assert path.startswith("site.test/%2E") is readable
        assert path.startswith("site.test/~") is not readable
    assert len(item_path(build(1))) == limit - 1
    assert len(item_path(build(2))) == limit


def test_a_wrong_argument_is_a_programming_error() -> None:
    for func in (external_id, canonical_link, item_path, collection_of):
        with pytest.raises(connector_api.InvalidValue):
            func("https://site.test/")  # type: ignore[arg-type]
