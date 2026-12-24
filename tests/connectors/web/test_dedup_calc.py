"""Criterion 11: identical content and the order-independent representative."""

import itertools

import pytest

from brain.connectors.web.dedup_calc import ContentIndex
from brain.connectors.web.identity_policy import revision_of
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api


def url(raw: str) -> WebUrl:
    result = normalise(raw)
    assert isinstance(result, WebUrl), raw[:80]
    return result


A = revision_of(b"page a")
B = revision_of(b"page b")
GROUP = [
    url("http://site.test/x"),
    url("https://site.test/x/"),
    url("https://site.test/x?utm=1"),
    url("https://site.test/x"),
    url("http://site.test/x/"),
]


def test_representative_is_independent_of_observation_order() -> None:
    expected = url("https://site.test/x")
    for size in (1, 2, 3, 5):
        for subset in itertools.combinations(GROUP, size):
            winners = set()
            for order in itertools.permutations(subset):
                index = ContentIndex()
                firsts = [index.observe(u, A) for u in order]
                assert firsts == [True] + [False] * (len(order) - 1)
                winners |= {index.representative(u) for u in order}
            assert len(winners) == 1
            if expected in subset:
                assert winners == {expected}


def test_the_rule_https_then_shorter_then_smaller() -> None:
    def winner(*raw: str) -> WebUrl:
        index = ContentIndex()
        for text in raw:
            index.observe(url(text), A)
        return index.representative(url(raw[0]))

    assert winner("http://s.test/", "https://s.test/") == url("https://s.test/")
    assert winner("https://s.test/a/", "https://s.test/a") == url(
        "https://s.test/a"
    )  # trailing slash twin
    assert winner("https://s.test/a?x=1", "https://s.test/a") == url(
        "https://s.test/a"
    )  # query twin
    assert winner("https://s.test/b", "https://s.test/a") == url("https://s.test/a")
    assert winner("http://s.test/", "https://s.test/very/long/path") == url(
        "https://s.test/very/long/path"
    )
    assert winner("http://s.test/a", "http://s.test/b") == url("http://s.test/a")
    # shorter text first, even when its code points are larger
    assert winner("https://s.test/b", "https://s.test/a/x") == url("https://s.test/b")
    assert winner("https://s.test/a/x", "https://s.test/b") == url("https://s.test/b")
    assert winner("http://s.test/b", "http://s.test/a/x") == url("http://s.test/b")


def test_urls_that_differ_only_in_case_are_different_pages() -> None:
    index = ContentIndex()
    upper, lower = url("https://s.test/Docs"), url("https://s.test/docs")
    assert index.observe(upper, A) is True
    assert index.observe(lower, A) is False  # same content, so one group
    assert index.group(upper) == index.group(lower) == (upper, lower)  # "D" before "d"
    other = ContentIndex()
    assert other.observe(upper, A) is True
    assert other.observe(lower, B) is True  # different content: each its own group
    assert other.group(upper) == (upper,)
    assert other.group(lower) == (lower,)
    query_upper, query_lower = url("https://s.test/q?v=ABC"), url("https://s.test/q?v=abc")
    third = ContentIndex()
    assert third.observe(query_upper, A) is True
    assert third.observe(query_lower, B) is True
    assert third.group(query_upper) == (query_upper,)
    assert third.group(query_lower) == (query_lower,)
    with pytest.raises(connector_api.InvalidValue):
        third.observe(query_lower, A)  # the lower-case URL is its own key, seen with digest B


def test_distinct_digests_never_merge() -> None:
    index = ContentIndex()
    one, two = url("https://site.test/one"), url("https://site.test/two")
    assert index.observe(one, A) is True
    assert index.observe(two, B) is True
    assert index.representative(one) == one
    assert index.representative(two) == two
    assert index.group(one) == (one,)


def test_observe_is_true_exactly_once_per_digest() -> None:
    index = ContentIndex()
    results = [index.observe(url(f"https://site.test/{n}"), A if n % 2 else B) for n in range(10)]
    assert results.count(True) == 2
    assert results[:2] == [True, True]
    assert not any(results[2:])


def test_observing_the_same_url_again() -> None:
    index = ContentIndex()
    page = url("https://site.test/x")
    assert index.observe(page, A) is True
    assert index.observe(page, A) is False
    with pytest.raises(connector_api.InvalidValue):
        index.observe(page, B)


def test_group_lists_the_representative_first() -> None:
    index = ContentIndex()
    for member in GROUP:
        index.observe(member, A)
    group = index.group(GROUP[0])
    assert group[0] == url("https://site.test/x")
    assert set(group) == set(GROUP)
    assert len(group) == len(GROUP)


def test_programming_errors() -> None:
    index = ContentIndex()
    page = url("https://site.test/x")
    for bad in ("", None, b"sha256:x", "a\x00b", "x" * 3000):
        with pytest.raises(connector_api.InvalidValue):
            index.observe(page, bad)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        index.observe("https://site.test/x", A)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        index.representative(page)


def test_a_page_read_again() -> None:
    """M12-53: what the first URL of a digest held goes to the next URL when it changes."""
    index = ContentIndex()
    a, b, c = (url(f"https://site.test/{name}") for name in "abc")
    old, new = revision_of(b"old"), revision_of(b"new")
    assert index.observe_again(a, old) == (True, None)
    assert index.observe_again(b, old) == (False, None)
    assert index.observe_again(c, old) == (False, None)
    assert index.observe_again(a, old) == (True, None)  # unchanged, and still the first
    assert index.observe_again(b, old) == (False, None)
    assert index.observe_again(c, None) == (False, None)  # it was not the first of anything
    assert index.observe_again(a, new) == (True, (b, old))
    assert index.observe_again(b, new) == (False, None)  # nobody else held the old one
    assert index.observe_again(a, None) == (False, (b, new))
    assert index.observe_again(a, None) == (False, None)
    assert index.observe_again(a, old) == (True, None)
