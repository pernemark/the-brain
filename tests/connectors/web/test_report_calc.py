"""Criterion 8 of M04-4: ``report_calc.CrawlReport`` and ``build_report``."""

from __future__ import annotations

from types import MappingProxyType

import pytest

from brain.connectors.web.frontier_calc import FRONTIER_REASONS
from brain.connectors.web.page_policy import PAGE_REASONS
from brain.connectors.web.report_calc import INCOMPLETE, TRANSIENT, CrawlReport, build_report
from brain.connectors.web.sitemaps import SITEMAP_REASONS
from brain.core import connector_api

ALL_CODES = FRONTIER_REASONS + SITEMAP_REASONS + PAGE_REASONS
CLEAN: tuple[dict[str, int], bool] = ({}, True)


def test_page_reasons_exactly() -> None:
    assert PAGE_REASONS == (
        "duplicate_content",
        "noindex",
        "redirected",
        "redirect_out_of_scope",
        "gone",
        "denied",
        "too_large",
        "fetch_refused",
        "fetch_failed",
        "host_unavailable",
        "link_invalid",
        "links_truncated",
        "url_budget",
    )


@pytest.mark.parametrize("code", sorted(set(ALL_CODES)))
def test_every_code_is_a_bounded_reason(code: str) -> None:
    assert connector_api.text_ok(code, connector_api.MAX_REASON_BYTES)
    assert len(code) <= 40
    assert code == code.lower()
    assert code.isascii()
    assert all(char.isalpha() or char == "_" for char in code)


def test_incomplete_and_transient_sets() -> None:
    assert {
        "too_large",
        "fetch_refused",
        "fetch_failed",
        "host_unavailable",
        "links_truncated",
        "url_budget",
    } == INCOMPLETE
    assert {"fetch_failed", "host_unavailable", "robots_unreachable"} == TRANSIENT


def test_an_empty_pass_is_complete() -> None:
    report = build_report(CLEAN, CLEAN, {})
    assert report == CrawlReport(MappingProxyType({}), True, False)


def test_counts_merge_the_three_sources() -> None:
    report = build_report(
        ({"seen": 4, "too_deep": 2}, True),
        ({"sitemap_url_invalid": 1}, True),
        {"gone": 3, "link_invalid": 2, "noindex": 0},
    )
    assert dict(report.counts) == {
        "gone": 3,
        "link_invalid": 2,
        "seen": 4,
        "sitemap_url_invalid": 1,
        "too_deep": 2,
    }
    assert list(report.counts) == sorted(report.counts)
    assert type(report.counts) is MappingProxyType
    assert report.complete is True
    assert report.transient is False


def test_the_same_code_from_two_sources_adds_up() -> None:
    report = build_report(({"duplicate_content": 1}, True), CLEAN, {"duplicate_content": 2})
    assert report.counts["duplicate_content"] == 3


@pytest.mark.parametrize("reason", sorted(INCOMPLETE))
def test_each_incomplete_reason(reason: str) -> None:
    report = build_report(CLEAN, CLEAN, {reason: 1})
    assert report.complete is False
    assert report.transient is (reason in TRANSIENT)


@pytest.mark.parametrize("reason", ["page_limit", "too_deep", "origin_limit", "robots_unreachable"])
def test_frontier_reasons_count_through_the_frontier_complete_flag(reason: str) -> None:
    complete = build_report(({reason: 1}, True), CLEAN, {})
    assert complete.complete is True
    assert build_report(({reason: 1}, False), CLEAN, {}).complete is False


def test_an_incomplete_sitemap_read() -> None:
    report = build_report(CLEAN, ({"sitemap_too_large": 1}, False), {})
    assert report.complete is False
    assert report.transient is False


@pytest.mark.parametrize("reason", sorted(TRANSIENT))
def test_each_transient_reason(reason: str) -> None:
    source = ({reason: 1}, True)
    report = (
        build_report(source, CLEAN, {})
        if reason == "robots_unreachable"
        else build_report(CLEAN, CLEAN, {reason: 1})
    )
    assert report.transient is True


@pytest.mark.parametrize(
    "reason",
    [
        "page_limit",
        "too_deep",
        "query_variants",
        "trap_segments",
        "trap_repeat",
        "url_budget",
        "origin_limit",
        "robots_disallowed",
        "gone",
        "denied",
        "noindex",
        "sitemap_failed",
    ],
)
def test_deterministic_reasons_are_not_transient(reason: str) -> None:
    assert build_report(({reason: 1}, True), CLEAN, {}).transient is False


@pytest.mark.parametrize(
    "counts",
    [
        {"Gone": 1},
        {"": 1},
        {"x" * 41: 1},
        {"gone": -1},
        {"gone": True},
        {"gone": 1.0},
        {1: 1},
        {"gone\n": 1},
        {"gon\u00e9": 1},
    ],
)
def test_bad_counts_are_refused(counts: dict[object, object]) -> None:
    with pytest.raises(connector_api.InvalidValue):
        build_report(CLEAN, CLEAN, counts)  # type: ignore[arg-type]


def test_the_report_is_exact() -> None:
    with pytest.raises(connector_api.InvalidValue):
        CrawlReport({"gone": 1}, True, False)
    with pytest.raises(connector_api.InvalidValue):
        CrawlReport(MappingProxyType({"gone": 0}), True, False)
    with pytest.raises(connector_api.InvalidValue):
        CrawlReport(MappingProxyType({}), 1, False)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        CrawlReport(MappingProxyType({}), True, None)  # type: ignore[arg-type]
    report = build_report(CLEAN, CLEAN, {"gone": 1})
    with pytest.raises(AttributeError):
        report.complete = False  # type: ignore[misc]
    with pytest.raises(TypeError):
        report.counts["gone"] = 2  # type: ignore[index]
