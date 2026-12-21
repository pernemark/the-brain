"""Criteria 4 to 6: path, query, fragment and relative references (table A)."""

import pytest

from brain.connectors.web.url_policy import QueryRule, QueryRules, Refused, WebUrl, normalise


def web_url(raw: str) -> WebUrl:
    result = normalise(raw)
    assert isinstance(result, WebUrl)
    return result


BASE = web_url("https://site.test/a/b/c.html")


def text_of(raw: str, *, base: WebUrl | None = None, query: QueryRules = QueryRules()) -> str:  # noqa: B008
    result = normalise(raw, base=base, query=query)
    assert isinstance(result, WebUrl), result
    return result.text


TABLE_A = [
    ("HTTPS://Site.TEST/", "https://site.test/"),
    ("https://site.test", "https://site.test/"),
    ("https://site.test:443/x", "https://site.test/x"),
    ("http://site.test:80/x", "http://site.test/x"),
    ("https://site.test:80/x", "https://site.test:80/x"),
    ("http://site.test:8080/x", "http://site.test:8080/x"),
    ("https://site.test./x", "https://site.test/x"),
    ("https://bücher.test/", "https://xn--bcher-kva.test/"),
    ("https://XN--BCHER-KVA.test/", "https://xn--bcher-kva.test/"),
    ("https://site\u3002test/", "https://site.test/"),
    ("https://[2001:DB8::0001]/", "https://[2001:db8::1]/"),
    ("https://site.test/a#frag", "https://site.test/a"),
    ("https://site.test/a/./b/../c", "https://site.test/a/c"),
    ("https://site.test/a/%2e%2E/c", "https://site.test/c"),
    ("https://site.test/../../x", "https://site.test/x"),
    ("https://site.test/%7euser/%41%62", "https://site.test/~user/Ab"),
    ("https://site.test/a%2fb", "https://site.test/a%2Fb"),
    ("https://site.test/a b", "https://site.test/a%20b"),
    ("https://site.test/\u00e4", "https://site.test/%C3%A4"),
    ("https://site.test/50%off", "https://site.test/50%25off"),
    ("https://site.test/docs/", "https://site.test/docs/"),
    ("https://site.test/docs", "https://site.test/docs"),
    ("https://site.test/a//b", "https://site.test/a//b"),
    ("  https://site.test/x \n", "https://site.test/x"),
    ("https://site.test/a?", "https://site.test/a"),
    ("https://site.test/a?b=2&a=1", "https://site.test/a?b=2&a=1"),
    ("https://site.test/a?a=1&&b=2&", "https://site.test/a?a=1&b=2"),
    ("https://site.test/a?q=a+b c", "https://site.test/a?q=a+b%20c"),
]


@pytest.mark.parametrize(("raw", "text"), TABLE_A, ids=[row[0] for row in TABLE_A])
def test_table_a(raw: str, text: str) -> None:
    assert text_of(raw) == text


def test_table_a_query_rows() -> None:
    sorted_rules = QueryRules(sort=True)
    assert (
        text_of("https://site.test/a?b=2&a=1", query=sorted_rules) == "https://site.test/a?a=1&b=2"
    )
    dropping = QueryRules((QueryRule("prefix", "utm_"), QueryRule("name", "sessionid")))
    raw = "https://site.test/a?utm_source=x&id=7&sessionid=9"
    assert text_of(raw, query=dropping) == "https://site.test/a?id=7"


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("../d.html", "https://site.test/a/d.html"),
        ("//other.test/x", "https://other.test/x"),
        ("?q=1", "https://site.test/a/b/c.html?q=1"),
        ("#top", "https://site.test/a/b/c.html"),
        ("", "https://site.test/a/b/c.html"),
        ("   ", "https://site.test/a/b/c.html"),
        ("d.html", "https://site.test/a/b/d.html"),
        ("/root", "https://site.test/root"),
        ("./", "https://site.test/a/b/"),
        ("https://x.test/y", "https://x.test/y"),
        ("%2e%2e/e", "https://site.test/a/e"),
    ],
)
def test_relative_table_a(raw: str, text: str) -> None:
    assert text_of(raw, base=BASE) == text


def test_relative_empty_query_reference_clears_the_query() -> None:
    base = normalise("https://site.test/p?x=1")
    assert isinstance(base, WebUrl)
    assert text_of("?", base=base) == "https://site.test/p"
    assert text_of("", base=base) == "https://site.test/p?x=1"
    assert text_of("#f", base=base) == "https://site.test/p?x=1"


RFC_BASE = web_url("http://a.test/b/c/d;p?q")
P = "http://a.test/b/c/"
RFC_NORMAL = [
    ("g", P + "g"),
    ("./g", P + "g"),
    ("g/", P + "g/"),
    ("/g", "http://a.test/g"),
    ("//g", "http://g/"),
    ("?y", "http://a.test/b/c/d;p?y"),
    ("g?y", P + "g?y"),
    ("#s", "http://a.test/b/c/d;p?q"),
    ("g#s", P + "g"),
    ("g?y#s", P + "g?y"),
    (";x", P + ";x"),
    ("g;x", P + "g;x"),
    ("g;x?y#s", P + "g;x?y"),
    ("", "http://a.test/b/c/d;p?q"),
    (".", P),
    ("./", P),
    ("..", "http://a.test/b/"),
    ("../", "http://a.test/b/"),
    ("../g", "http://a.test/b/g"),
    ("../..", "http://a.test/"),
    ("../../", "http://a.test/"),
    ("../../g", "http://a.test/g"),
]
RFC_ABNORMAL = [
    ("../../../g", "http://a.test/g"),
    ("../../../../g", "http://a.test/g"),
    ("/./g", "http://a.test/g"),
    ("/../g", "http://a.test/g"),
    ("g.", P + "g."),
    (".g", P + ".g"),
    ("g..", P + "g.."),
    ("..g", P + "..g"),
    ("./../g", "http://a.test/b/g"),
    ("./g/.", P + "g/"),
    ("g/./h", P + "g/h"),
    ("g/../h", P + "h"),
    ("g;x=1/./y", P + "g;x=1/y"),
    ("g;x=1/../y", P + "y"),
    ("g?y/./x", P + "g?y/./x"),
    ("g?y/../x", P + "g?y/../x"),
    ("g#s/./x", P + "g"),
    ("g#s/../x", P + "g"),
]


@pytest.mark.parametrize(("raw", "text"), RFC_NORMAL + RFC_ABNORMAL, ids=lambda v: repr(v))
def test_relative(raw: str, text: str) -> None:
    assert text_of(raw, base=RFC_BASE) == text


def test_relative_strict_scheme_and_non_http_schemes() -> None:
    assert normalise("http:g", base=RFC_BASE) == Refused("host")
    assert normalise("g:h", base=RFC_BASE) == Refused("scheme")
    assert normalise("http:x", base=BASE) == Refused("host")
    assert normalise("https:/x", base=BASE) == Refused("host")


def test_scheme_relative_takes_the_bases_scheme() -> None:
    http_base = normalise("http://site.test/")
    assert isinstance(http_base, WebUrl)
    assert text_of("//o.test:8080/x", base=http_base) == "http://o.test:8080/x"


def test_path_keeps_case_and_slashes() -> None:
    assert text_of("https://site.test/Docs/INDEX.html") == "https://site.test/Docs/INDEX.html"
    assert text_of("https://site.test/index.html") == "https://site.test/index.html"
    assert text_of("https://site.test//") == "https://site.test//"
    assert text_of("https://site.test/a/..") == "https://site.test/"
    assert text_of("https://site.test/a/b/..") == "https://site.test/a/"
    assert text_of("https://site.test/.../x") == "https://site.test/.../x"


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("https://site.test/%2f%2F", "https://site.test/%2F%2F"),
        ("https://site.test/%3a%3A", "https://site.test/%3A%3A"),
        ("https://site.test/%7E%2d%2E%5f", "https://site.test/~-._"),
        ("https://site.test/a%zzb", "https://site.test/a%25zzb"),
        ("https://site.test/a%", "https://site.test/a%25"),
        ("https://site.test/a%4", "https://site.test/a%254"),
        ('https://site.test/"<>^`{|}[]', "https://site.test/%22%3C%3E%5E%60%7B%7C%7D%5B%5D"),
        ("https://site.test/!$&'()*+,;=:@", "https://site.test/!$&'()*+,;=:@"),
        ("https://site.test/日本", "https://site.test/%E6%97%A5%E6%9C%AC"),
        ("https://site.test/%C3%a4", "https://site.test/%C3%A4"),
        ("https://site.test/a%23b%3Fc", "https://site.test/a%23b%3Fc"),
        ("https://site.test/e\u0301", "https://site.test/e%CC%81"),
    ],
)
def test_path_escapes(raw: str, text: str) -> None:
    assert text_of(raw) == text


def test_query() -> None:
    rules = QueryRules((QueryRule("prefix", "utm_"), QueryRule("name", "sessionid")))
    base = "https://site.test/a?"
    # A name written with an escape of an unreserved character is matched after decoding.
    assert text_of(base + "utm%5Fsource=x&id=7", query=rules) == "https://site.test/a?id=7"
    assert text_of(base + "sessionid&id=7&SESSIONID=1", query=rules) == (
        "https://site.test/a?id=7&SESSIONID=1"
    )
    assert text_of(base + "xsessionid=1&sessionidx=2", query=rules) == (
        "https://site.test/a?xsessionid=1&sessionidx=2"
    )
    assert text_of(base + "utm_a=1&utm_b=2", query=rules) == "https://site.test/a"
    # Order is kept unless sorting is on; sorting is stable for a repeated name.
    raw = base + "b=2&a=2&a=1&c&b=1"
    assert text_of(raw) == "https://site.test/a?b=2&a=2&a=1&c&b=1"
    assert text_of(raw, query=QueryRules(sort=True)) == "https://site.test/a?a=2&a=1&b=2&b=1&c"
    # ``+`` is kept and ``;`` is not a separator.
    assert text_of(base + "q=a+b;c=d&e=1") == "https://site.test/a?q=a+b;c=d&e=1"
    assert text_of(base + "a=1;b=2", query=QueryRules((QueryRule("name", "b"),))) == (
        "https://site.test/a?a=1;b=2"
    )
    assert text_of(base + "a/b?c=d") == "https://site.test/a?a/b?c=d"
    assert text_of(base + "&&&") == "https://site.test/a"
    assert text_of(base + "a=%7e%2f&b[]=1") == "https://site.test/a?a=~%2F&b%5B%5D=1"


def test_query_sort_compares_code_points_after_normalising() -> None:
    rules = QueryRules(sort=True)
    assert text_of("https://site.test/?b=1&B=1&%C3%A4=1&a=1", query=rules) == (
        "https://site.test/?%C3%A4=1&B=1&a=1&b=1"
    )


def test_query_rules_are_exact_frozen_values() -> None:
    rule = QueryRule("name", "x")
    with pytest.raises(AttributeError):
        rule.value = "y"  # type: ignore[misc]
    with pytest.raises(ValueError, match="query rule"):
        QueryRule("other", "x")
    with pytest.raises(ValueError, match="query rule"):
        QueryRule("name", "")
    with pytest.raises(ValueError, match="drop"):
        QueryRules(drop=[rule])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="sort"):
        QueryRules(sort=1)  # type: ignore[arg-type]
    with pytest.raises(AttributeError):
        QueryRules().sort = True  # type: ignore[misc]


def test_fragment_is_never_part_of_identity() -> None:
    assert text_of("https://site.test/a?x=1#frag?y=2/z") == "https://site.test/a?x=1"
    assert text_of("https://site.test/a#") == "https://site.test/a"
