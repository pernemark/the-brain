"""Criterion 10: the frontier, driven over synthetic site graphs (no I/O)."""

from collections import deque
from collections.abc import Callable

import pytest

from brain.connectors.web import frontier_calc
from brain.connectors.web.config_policy import CrawlConfig, parse_config
from brain.connectors.web.frontier_calc import FRONTIER_REASONS, Frontier
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

HOST = "https://site.test"
SEGMENTS_BOUND = frontier_calc.MAX_PATH_SEGMENTS
REPEATS_BOUND = frontier_calc.MAX_SEGMENT_REPEATS


def url(raw: str, base: WebUrl | None = None) -> WebUrl:
    result = normalise(raw, base=base)
    assert isinstance(result, WebUrl), raw[:80]
    return result


def config(**settings: object) -> CrawlConfig:
    return parse_config(
        {"seeds": [{"url": f"{HOST}/"}], "include": [{"host": "site.test"}], **settings}
    )


Links = Callable[[WebUrl], list[str]]


def crawl(cfg: CrawlConfig, links: Links) -> tuple[Frontier, list[str]]:
    """Breadth-first over a synthetic graph; returns the frontier and the visit order."""
    frontier = Frontier(cfg)
    for seed in cfg.seeds:
        frontier.offer(seed, 0)
    visited: list[str] = []
    steps = 0
    while (item := frontier.pop()) is not None:
        page, depth = item
        visited.append(page.text)
        for link in links(page):
            target = normalise(link, base=page)
            if isinstance(target, WebUrl):
                frontier.offer(target, depth + 1)
        steps += 1
        assert steps < 5000, "the crawl does not end"
    return frontier, visited


def graph(edges: dict[str, list[str]]) -> Links:
    return lambda page: edges.get(page.text, [])


def test_two_page_loop_and_self_link_end_at_seen() -> None:
    edges = {
        f"{HOST}/": ["a", "b"],
        f"{HOST}/a": ["b", "a", "/"],
        f"{HOST}/b": ["a", "/", "b"],
    }
    frontier, visited = crawl(config(), graph(edges))
    assert visited == [f"{HOST}/", f"{HOST}/a", f"{HOST}/b"]
    assert frontier.refused == {"seen": 6}
    assert frontier.complete


def test_relative_link_trap_that_grows_the_path() -> None:
    frontier, visited = crawl(
        config(), lambda page: ["a/"] if page.path.startswith("/a") or page.path == "/" else []
    )
    assert visited == [f"{HOST}/", f"{HOST}/a/", f"{HOST}/a/a/", f"{HOST}/a/a/a/"]
    assert frontier.refused == {"trap_repeat": 1}
    assert not frontier.complete


def test_long_path_trap_with_distinct_segments() -> None:
    def links(page: WebUrl) -> list[str]:
        count = 0 if page.path == "/" else len(page.path.strip("/").split("/"))
        return [f"s{count}/t{count}/"]

    frontier, visited = crawl(config(max_depth=50), links)
    assert len(visited) == SEGMENTS_BOUND // 2 + 1  # two segments a step: 64 fit, 66 do not
    assert frontier.refused == {"trap_segments": 1}
    assert not frontier.complete


def test_calendar_trap_stops_at_the_query_variant_budget() -> None:
    def links(page: WebUrl) -> list[str]:
        month = int((page.query or "month=0").split("=")[1])
        return [f"/cal?month={month + 1}"]

    seed = url(f"{HOST}/cal?month=0")
    cfg = parse_config(
        {
            "seeds": [{"url": seed.text}],
            "include": [{"host": "site.test"}],
            "max_query_variants": 5,
            "max_depth": 50,
        }
    )
    frontier, visited = crawl(cfg, links)
    assert len(visited) == 5
    assert visited[-1] == f"{HOST}/cal?month=4"
    assert frontier.refused == {"query_variants": 1}
    assert not frontier.complete


def test_chain_deeper_than_max_depth() -> None:
    frontier, visited = crawl(
        config(max_depth=3),
        lambda page: [f"/p{int(page.path[2:] or 0) + 1}"] if page.path != "/" else ["/p1"],
    )
    assert visited == [f"{HOST}/", f"{HOST}/p1", f"{HOST}/p2", f"{HOST}/p3"]
    assert frontier.refused == {"too_deep": 1}
    assert not frontier.complete


def test_more_pages_than_max_pages() -> None:
    edges = {f"{HOST}/": [f"/n{n}" for n in range(10)]}
    frontier, visited = crawl(config(max_pages=4), graph(edges))
    assert visited == [f"{HOST}/", f"{HOST}/n0", f"{HOST}/n1", f"{HOST}/n2"]
    assert frontier.refused == {"page_limit": 7}
    assert not frontier.complete


def test_two_urls_redirecting_to_one() -> None:
    frontier = Frontier(config())
    x, y, final = url(f"{HOST}/x"), url(f"{HOST}/y"), url(f"{HOST}/final")
    assert frontier.offer(x, 2) is None
    assert frontier.offer(y, 2) is None
    assert frontier.redirected(x, final) is None
    assert frontier.redirected(y, final) == "seen"
    assert [frontier.pop(), frontier.pop(), frontier.pop(), frontier.pop()] == [
        (x, 2),
        (y, 2),
        (final, 2),
        None,
    ]
    assert frontier.offer(x, 1) == "seen"  # the alias is seen for later offers
    assert frontier.complete


def test_breadth_first_order_is_deterministic() -> None:
    edges = {
        f"{HOST}/": ["a", "b"],
        f"{HOST}/a": ["c", "d"],
        f"{HOST}/b": ["e", "a"],
        f"{HOST}/c": ["f"],
    }
    first = crawl(config(), graph(edges))[1]
    assert first == [f"{HOST}/{p}" for p in ("", "a", "b", "c", "d", "e", "f")]
    assert crawl(config(), graph(edges))[1] == first


def test_each_url_is_admitted_at_most_once() -> None:
    frontier = Frontier(config())
    page = url(f"{HOST}/a")
    assert [frontier.offer(page, 0) for _ in range(3)] == [None, "seen", "seen"]
    assert frontier.pop() == (page, 0)
    assert frontier.pop() is None
    assert frontier.offer(page, 5) == "seen"  # popped, still seen


def link(n: int) -> WebUrl:
    return url(f"{HOST}/p{n}")


def test_bound_of_trap_segments() -> None:
    frontier = Frontier(config(max_depth=50))
    fits = url(HOST + "".join(f"/s{n}" for n in range(SEGMENTS_BOUND)))
    over = url(HOST + "".join(f"/s{n}" for n in range(SEGMENTS_BOUND + 1)))
    trailing = url(HOST + "".join(f"/t{n}" for n in range(SEGMENTS_BOUND)) + "/")
    assert frontier.offer(fits, 0) is None
    assert frontier.offer(trailing, 0) is None  # a trailing slash adds no segment
    assert frontier.offer(over, 0) == "trap_segments"
    assert frontier.refused == {"trap_segments": 1}


def test_bound_of_trap_repeat() -> None:
    frontier = Frontier(config())
    assert REPEATS_BOUND == 3
    assert frontier.offer(url(f"{HOST}/a/b/a/b/a/x"), 0) is None  # a three times
    assert frontier.offer(url(f"{HOST}/a/b/a/b/a/b/a/x"), 0) == "trap_repeat"
    assert frontier.offer(url(f"{HOST}/2026/01/01/"), 0) is None
    assert frontier.offer(url(f"{HOST}/x//x//x//y//y"), 0) is None  # empty segments do not count
    assert frontier.offer(url(f"{HOST}/y/y/y/y"), 0) == "trap_repeat"


def test_bound_of_max_depth() -> None:
    frontier = Frontier(config(max_depth=2))
    assert frontier.offer(link(1), 2) is None
    assert frontier.offer(link(2), 3) == "too_deep"
    assert frontier.offer(link(3), 0) is None
    assert frontier.complete is False


def test_bound_of_max_pages() -> None:
    frontier = Frontier(config(max_pages=3))
    assert [frontier.offer(link(n), 0) for n in range(4)] == [None, None, None, "page_limit"]
    assert frontier.offer(link(0), 0) == "seen"  # a seen URL is reported as seen, not page_limit


def test_bound_of_max_query_variants() -> None:
    frontier = Frontier(config(max_query_variants=3))
    results = [frontier.offer(url(f"{HOST}/c?m={n}"), 0) for n in range(4)]
    assert results == [None, None, None, "query_variants"]
    assert frontier.offer(url(f"{HOST}/c"), 0) == "query_variants"  # the bare URL is one of them
    assert frontier.offer(url(f"{HOST}/d"), 0) is None  # another path has its own budget
    assert frontier.offer(url("http://site.test/c?m=9"), 0) is None  # and another scheme
    assert frontier.offer(url(f"{HOST}:8443/c?m=9"), 0) == "out_of_scope"


def test_query_variant_budget_is_per_scheme_host_port_and_path() -> None:
    cfg = parse_config(
        {
            "seeds": [{"url": f"{HOST}/"}],
            "include": [{"host": "site.test"}, {"host": "site.test", "port": 8443}],
            "max_query_variants": 1,
        }
    )
    frontier = Frontier(cfg)
    assert frontier.offer(url("https://site.test/c?m=1"), 0) is None
    assert frontier.offer(url("https://site.test/c?m=2"), 0) == "query_variants"
    assert frontier.offer(url("http://site.test/c?m=1"), 0) is None  # another scheme
    assert frontier.offer(url("http://site.test/c?m=2"), 0) == "query_variants"
    assert frontier.offer(url("https://site.test:8443/c?m=1"), 0) is None  # another port
    assert frontier.offer(url("https://site.test:8443/c?m=2"), 0) == "query_variants"
    assert frontier.offer(url("http://site.test:8443/c?m=1"), 0) is None  # both
    assert frontier.offer(url("https://site.test/C?m=1"), 0) is None  # another path (case)
    assert frontier.refused == {"query_variants": 3}


def test_urls_that_differ_only_in_case_are_different_pages() -> None:
    frontier = Frontier(config())
    assert frontier.offer(url(f"{HOST}/Docs"), 0) is None
    assert frontier.offer(url(f"{HOST}/docs"), 0) is None
    assert frontier.offer(url(f"{HOST}/q?v=ABC"), 0) is None
    assert frontier.offer(url(f"{HOST}/q?v=abc"), 0) is None
    assert frontier.offer(url(f"{HOST}/Docs"), 0) == "seen"
    assert [u.text for u, _ in iter(frontier.pop, None)] == [
        f"{HOST}/Docs",
        f"{HOST}/docs",
        f"{HOST}/q?v=ABC",
        f"{HOST}/q?v=abc",
    ]
    aliased = Frontier(config())
    aliased.offer(url(f"{HOST}/Old"), 0)
    assert aliased.redirected(url(f"{HOST}/Old"), url(f"{HOST}/old")) is None
    assert aliased.offer(url(f"{HOST}/Old"), 0) == "seen"
    assert aliased.offer(url(f"{HOST}/OLD"), 0) is None


def test_scope_is_checked_before_the_traps() -> None:
    cfg = parse_config(
        {
            "seeds": [{"url": f"{HOST}/"}],
            "include": [{"host": "site.test"}],
            "exclude": [{"path_prefix": "/no/"}],
        }
    )
    frontier = Frontier(cfg)
    assert frontier.offer(url("https://other.test/a/a/a/a/a"), 0) == "out_of_scope"
    assert frontier.offer(url(f"{HOST}/no" + "/s" * 70), 0) == "excluded"
    assert frontier.offer(url(f"{HOST}/no/a/a/a/a/a"), 0) == "excluded"
    assert frontier.offer(url("https://other.test" + "/s" * 70), 0) == "out_of_scope"
    assert frontier.refused == {"out_of_scope": 2, "excluded": 2}
    assert frontier.complete


def test_the_bare_url_counts_as_one_variant() -> None:
    frontier = Frontier(config(max_query_variants=2))
    assert frontier.offer(url(f"{HOST}/c"), 0) is None
    assert frontier.offer(url(f"{HOST}/c?m=1"), 0) is None
    assert frontier.offer(url(f"{HOST}/c?m=2"), 0) == "query_variants"


def test_first_failing_reason_wins() -> None:
    cfg = parse_config(
        {
            "seeds": [{"url": f"{HOST}/"}],
            "include": [{"host": "site.test"}],
            "exclude": [{"path_prefix": "/no/"}],
            "max_depth": 1,
            "max_pages": 1,
            "max_query_variants": 1,
        }
    )
    frontier = Frontier(cfg)
    assert frontier.offer(url("https://other.test/"), 9) == "out_of_scope"
    deep_trap = url(HOST + "/a" * 5)
    assert frontier.offer(deep_trap, 9) == "trap_repeat"
    assert frontier.offer(url(f"{HOST}/no/x"), 9) == "excluded"
    assert frontier.offer(link(1), 9) == "too_deep"
    assert frontier.offer(link(1), 0) is None
    assert frontier.offer(link(1), 9) == "too_deep"  # too_deep before seen
    assert frontier.offer(link(1), 0) == "seen"  # seen before page_limit and query_variants
    assert frontier.offer(url(f"{HOST}/p1?x=1"), 0) == "query_variants"  # before page_limit
    assert frontier.offer(link(2), 0) == "page_limit"


def test_complete_is_false_only_for_the_budget_and_trap_reasons() -> None:
    cfg = parse_config(
        {
            "seeds": [{"url": f"{HOST}/"}],
            "include": [{"host": "site.test"}],
            "exclude": [{"path_prefix": "/no/"}],
        }
    )
    frontier = Frontier(cfg)
    frontier.offer(url("https://other.test/"), 0)
    frontier.offer(url(f"{HOST}/no/x"), 0)
    frontier.offer(url(f"{HOST}/ok"), 0)
    frontier.offer(url(f"{HOST}/ok"), 0)
    assert frontier.complete
    assert frontier.refused == {"out_of_scope": 1, "excluded": 1, "seen": 1}
    for reason in ("trap_segments", "trap_repeat", "too_deep", "query_variants", "page_limit"):
        fresh = Frontier(cfg if reason != "page_limit" else config(max_pages=2))
        assert fresh.complete
        provoke(fresh, reason)
        assert reason in fresh.refused
        assert not fresh.complete, reason


def provoke(frontier: Frontier, reason: str) -> None:
    if reason == "trap_segments":
        frontier.offer(url(HOST + "".join(f"/s{n}" for n in range(65))), 0)
    elif reason == "trap_repeat":
        frontier.offer(url(f"{HOST}/a/a/a/a"), 0)
    elif reason == "too_deep":
        frontier.offer(link(1), 11)
    elif reason == "query_variants":
        for n in range(101):
            frontier.offer(url(f"{HOST}/q?{n}"), 0)
    else:
        for n in range(3):
            frontier.offer(link(n), 0)


def test_refused_is_a_read_only_snapshot() -> None:
    frontier = Frontier(config())
    frontier.offer(url("https://other.test/"), 0)
    view = frontier.refused
    with pytest.raises(TypeError):
        view["x"] = 1  # type: ignore[index]
    frontier.offer(url("https://other.test/"), 0)
    assert frontier.refused == {"out_of_scope": 2}


def test_redirected_rules() -> None:
    frontier = Frontier(config(max_pages=3))
    a, b, c = link(1), link(2), link(3)
    with pytest.raises(connector_api.InvalidValue):
        frontier.redirected(a, b)  # never admitted
    frontier.offer(a, 4)
    # the final is offered at the requested URL's depth
    assert frontier.redirected(a, b) is None
    assert frontier.pop() == (a, 4)
    assert frontier.pop() == (b, 4)
    # the alias counts against the page budget with the admitted URLs
    assert frontier.offer(c, 0) is None
    assert frontier.offer(link(4), 0) == "page_limit"
    # redirecting to itself changes nothing
    assert frontier.redirected(c, c) is None
    assert frontier.offer(c, 0) == "seen"


def test_redirect_final_out_of_scope_or_deep_is_refused_with_the_scope_reason() -> None:
    frontier = Frontier(config(max_depth=1))
    a = link(1)
    frontier.offer(a, 1)
    assert frontier.redirected(a, url("https://other.test/x")) == "out_of_scope"
    assert frontier.refused == {"out_of_scope": 1}
    assert frontier.offer(a, 1) == "seen"  # the requested URL stays an alias
    assert frontier.redirected(a, link(2)) is None  # depth 1 is still allowed


def test_alias_is_not_an_item_and_never_admitted_again() -> None:
    frontier = Frontier(config())
    a, b = link(1), link(2)
    frontier.offer(a, 0)
    frontier.redirected(a, b)
    assert frontier.offer(a, 0) == "seen"
    assert frontier.offer(b, 0) == "seen"


def test_memory_is_bounded_by_max_pages() -> None:
    frontier = Frontier(config(max_pages=50, max_query_variants=10_000))
    for n in range(2000):
        page = url(f"{HOST}/p{n}?v={n}")
        if frontier.offer(page, 0) is None and n % 3 == 0:
            frontier.redirected(page, url(f"{HOST}/final{n}"))
    # the bookkeeping is private on purpose; this test is the one place that looks inside
    assert len(frontier._admitted) + len(frontier._aliases) <= 50
    assert len(frontier._variants) <= 50
    assert len(frontier._queue) <= 50
    assert sum(frontier.refused.values()) > 1900


def test_frontier_reasons() -> None:
    assert FRONTIER_REASONS == (
        "out_of_scope",
        "excluded",
        "trap_segments",
        "trap_repeat",
        "too_deep",
        "seen",
        "query_variants",
        "page_limit",
        "redirect_out_of_scope",
        "duplicate_content",
        "robots_disallowed",
        "robots_unreachable",
        "origin_limit",
    )
    for code in FRONTIER_REASONS:
        assert code.isascii()
        assert code == code.lower()
        assert code.replace("_", "").isalpha()
        assert len(code) <= 40
        assert connector_api.text_ok(code, connector_api.MAX_REASON_BYTES)


def test_programming_errors() -> None:
    frontier = Frontier(config())
    for bad_depth in (-1, True, 1.0, "1", None):
        with pytest.raises(connector_api.InvalidValue):
            frontier.offer(link(1), bad_depth)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        frontier.offer("https://site.test/", 0)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        Frontier({})  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        frontier.redirected("a", link(1))  # type: ignore[arg-type]


def test_queue_is_a_deque_of_pairs() -> None:
    frontier = Frontier(config())
    frontier.offer(link(1), 3)
    assert isinstance(frontier._queue, deque)
