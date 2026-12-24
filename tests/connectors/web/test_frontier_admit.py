"""Criterion 9: the frontier's admission callback."""

from collections.abc import Callable

import pytest

from brain.connectors.web.frontier_calc import (
    ADMIT_REASONS,
    FRONTIER_REASONS,
    MAX_PATH_SEGMENTS,
    Frontier,
)
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

from .site_support import SITE, crawl_config, url


def returning(reason: str) -> Callable[[WebUrl], str | None]:
    return lambda target: reason


def test_admit_reasons_are_frontier_reasons() -> None:
    assert ADMIT_REASONS == ("robots_disallowed", "robots_unreachable", "origin_limit")
    assert set(ADMIT_REASONS) <= set(FRONTIER_REASONS)
    for code in ADMIT_REASONS:
        assert connector_api.text_ok(code, connector_api.MAX_REASON_BYTES)
        assert len(code) <= 40


def test_without_admit_nothing_changes() -> None:
    frontier = Frontier(crawl_config())
    assert frontier.offer(url(f"{SITE}/a"), 0) is None
    assert frontier.complete


def test_an_out_of_scope_url_never_reaches_admit() -> None:
    seen: list[str] = []

    def admit(target: WebUrl) -> str | None:
        seen.append(target.text)
        return None

    frontier = Frontier(crawl_config(), admit=admit)
    assert frontier.offer(url("https://elsewhere.test/a"), 0) == "out_of_scope"
    assert frontier.offer(url(f"{SITE}/a"), 0) is None
    assert seen == [f"{SITE}/a"]


def test_admit_runs_before_the_trap_checks() -> None:
    deep = url(f"{SITE}/" + "/".join(f"s{n}" for n in range(MAX_PATH_SEGMENTS + 1)))
    frontier = Frontier(crawl_config(), admit=returning("robots_disallowed"))
    assert frontier.offer(deep, 0) == "robots_disallowed"
    assert dict(frontier.refused) == {"robots_disallowed": 1}


def test_admit_runs_before_depth_and_seen() -> None:
    allow = {"on": True}
    frontier = Frontier(
        crawl_config(max_depth=0),
        admit=lambda target: None if allow["on"] else "robots_unreachable",
    )
    assert frontier.offer(url(f"{SITE}/a"), 0) is None
    allow["on"] = False
    assert frontier.offer(url(f"{SITE}/a"), 0) == "robots_unreachable"  # not "seen"
    assert frontier.offer(url(f"{SITE}/b"), 5) == "robots_unreachable"  # not "too_deep"


@pytest.mark.parametrize(
    ("reason", "complete"),
    [("robots_disallowed", True), ("robots_unreachable", False), ("origin_limit", False)],
)
def test_each_reason_and_its_effect_on_complete(reason: str, complete: bool) -> None:
    frontier = Frontier(crawl_config(), admit=returning(reason))
    assert frontier.offer(url(f"{SITE}/a"), 0) == reason
    assert frontier.complete is complete
    assert frontier.pop() is None  # nothing was admitted
    assert dict(frontier.refused) == {reason: 1}


def test_an_unknown_reason_is_a_programming_error() -> None:
    for bad in ("seen", "page_limit", "robots", "", "ROBOTS_DISALLOWED"):
        frontier = Frontier(crawl_config(), admit=returning(bad))
        with pytest.raises(connector_api.InvalidValue):
            frontier.offer(url(f"{SITE}/a"), 0)
        assert dict(frontier.refused) == {}


def test_a_redirect_whose_final_url_is_disallowed() -> None:
    frontier = Frontier(
        crawl_config(),
        admit=lambda t: "robots_disallowed" if t.path.startswith("/private") else None,
    )
    start = url(f"{SITE}/start")
    assert frontier.offer(start, 0) is None
    assert frontier.redirected(start, url(f"{SITE}/private/x")) == "robots_disallowed"
    assert frontier.refused["robots_disallowed"] == 1
    assert frontier.pop() == (start, 0) or frontier.pop() is None  # the alias is not an item


def test_a_known_page_is_admitted_without_being_queued() -> None:
    """M12-53 decision 2: no depth and no number of pages refuses it, and nothing is counted."""
    frontier = Frontier(crawl_config(max_pages=1, max_depth=0, max_query_variants=2))
    assert frontier.offer(url(f"{SITE}/a?n=1"), 0) is None
    assert frontier.admit_known(url(f"{SITE}/b")) is None
    assert frontier.admit_known(url(f"{SITE}/a?n=2")) is None
    assert frontier.admit_known(url(f"{SITE}/a?n=3")) == "query_variants"  # the pass's is one
    assert frontier.admit_known(url("https://elsewhere.test/a")) == "out_of_scope"
    assert frontier.admit_known(url(f"{SITE}/" + "s/" * MAX_PATH_SEGMENTS + "a")) == "trap_segments"
    assert frontier.admit_known(url(f"{SITE}/x/x/x/x")) == "trap_repeat"
    assert dict(frontier.refused) == {}
    assert frontier.complete
    assert frontier.pop() == (url(f"{SITE}/a?n=1"), 0)
    assert frontier.pop() is None


@pytest.mark.parametrize("reason", ADMIT_REASONS)
def test_admit_refuses_a_known_page_too(reason: str) -> None:
    frontier = Frontier(crawl_config(max_query_variants=1), admit=returning(reason))
    for _ in range(2):  # a refusal takes no query variant
        assert frontier.admit_known(url(f"{SITE}/a?n=1")) == reason
    with pytest.raises(connector_api.InvalidValue):
        Frontier(crawl_config(), admit=returning("other")).admit_known(url(f"{SITE}/a"))
