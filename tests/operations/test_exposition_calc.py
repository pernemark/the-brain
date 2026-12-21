"""The exposition renderer and the sample checks (M12-1 criterion 2). Pure: no I/O, no database."""

from __future__ import annotations

import math
import secrets

import pytest

from brain.operations import exposition_calc, metric_samples
from brain.operations.exposition_calc import Family, escape_label, render
from tests.operations.exposition_grammar import parse

GAUGE = Family("brain_sources", "gauge", "Sources by connector type and enabled flag.")
DECLARED = (GAUGE, Family("brain_jobs", "gauge", "Jobs by kind and state."))


def _canary() -> str:
    return f"LEAK-CANARY-{secrets.token_hex(8)}"


def test_gauge_counter_and_histogram_families_have_help_and_type() -> None:
    catalog = [("brain_sources", (("connector_type", "web"), ("enabled", "true")), 3)]
    collected = [
        ("brain_api_requests_total", (("method", "GET"), ("route", "/x"), ("status", "200")), 2.0),
        ("brain_api_request_duration_seconds_bucket", (("le", "0.5"), ("route", "/x")), 1.0),
        ("brain_api_request_duration_seconds_bucket", (("le", "+Inf"), ("route", "/x")), 2.0),
        ("brain_api_request_duration_seconds_count", (("route", "/x"),), 2.0),
        ("brain_api_request_duration_seconds_sum", (("route", "/x"),), 0.75),
    ]
    body, dropped = render(DECLARED, catalog, collected)
    assert dropped == 0
    families = parse(body)
    assert {name: f.type for name, f in families.items()} == {
        "brain_sources": "gauge",
        "brain_api_requests_total": "counter",
        "brain_api_request_duration_seconds": "histogram",
    }
    assert families["brain_sources"].help == GAUGE.help
    assert families["brain_api_request_duration_seconds"].help == exposition_calc.COLLECTED_HELP
    assert body.splitlines()[:2] == [
        f"# HELP brain_api_request_duration_seconds {exposition_calc.COLLECTED_HELP}",
        "# TYPE brain_api_request_duration_seconds histogram",
    ]
    assert 'brain_api_request_duration_seconds_bucket{route="/x",le="+Inf"} 2.0' in body
    assert 'brain_sources{connector_type="web",enabled="true"} 3' in body


def test_a_label_value_is_escaped_exactly() -> None:
    canary = _canary()
    raw = f'a\\b"c\nd é {canary}'
    body, dropped = render(DECLARED, [("brain_sources", (("connector_type", raw),), 1)], [])
    assert dropped == 0
    line = body.splitlines()[2]
    assert line == f'brain_sources{{connector_type="a\\\\b\\"c\\nd é {canary}"}} 1'
    assert escape_label(raw) == f'a\\\\b\\"c\\nd é {canary}'
    families = parse(body)
    assert families["brain_sources"].samples == [("brain_sources", {"connector_type": raw}, 1.0)]
    # The non-ASCII text is written as UTF-8, unescaped.
    assert "é" in body


def test_help_text_is_escaped() -> None:
    assert exposition_calc.escape_help("a\\b\nc") == "a\\\\b\\nc"


def test_order_is_stable_and_each_family_is_emitted_once() -> None:
    samples = [
        ("brain_jobs", (("kind", "sync"), ("state", "queued")), 1),
        ("brain_sources", (("connector_type", "web"), ("enabled", "true")), 2),
        ("brain_jobs", (("state", "dead"), ("kind", "index")), 3),
        ("brain_sources", (("enabled", "false"), ("connector_type", "files")), 4),
        ("brain_jobs", (("kind", "extract"), ("state", "failed")), 5),
    ]
    first, _ = render(DECLARED, samples, [])
    for _ in range(5):
        shuffled = list(samples)
        secrets.SystemRandom().shuffle(shuffled)
        assert render(DECLARED, shuffled, [])[0] == first
    lines = first.splitlines()
    assert [line for line in lines if line.startswith("# TYPE")] == [
        "# TYPE brain_jobs gauge",
        "# TYPE brain_sources gauge",
    ]
    assert lines[2:5] == [
        'brain_jobs{kind="extract",state="failed"} 5',
        'brain_jobs{kind="index",state="dead"} 3',
        'brain_jobs{kind="sync",state="queued"} 1',
    ]
    parse(first)


def test_histogram_buckets_are_ordered_by_bound() -> None:
    bounds = ["10.0", "0.005", "+Inf", "2.5", "0.5"]
    collected = [("brain_x_seconds_bucket", (("le", b),), float(i)) for i, b in enumerate(bounds)]
    body, dropped = render((), [], collected)
    assert dropped == 0
    les = [labels["le"] for _, labels, _ in parse(body)["brain_x_seconds"].samples]
    assert les == ["0.005", "0.5", "2.5", "10.0", "+Inf"]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, -1, -0.5])
def test_nan_infinities_and_negative_values_are_dropped(value: float) -> None:
    good = ("brain_sources", (("connector_type", "web"),), 1)
    bad = ("brain_jobs", (("kind", "sync"),), value)
    body, dropped = render(DECLARED, [good, bad], [("brain_other", (), value)])
    assert dropped == 2
    assert "brain_jobs" not in body
    assert "brain_other" not in body
    assert "nan" not in body.lower()
    assert "inf" not in body.lower()
    parse(body)


@pytest.mark.parametrize(
    "sample",
    [
        ("brain-x", (), 1.0),
        ("brainx", (), 1.0),
        ("brain_X", (), 1.0),
        ("other_metric", (), 1.0),
        ("brain_x", (("name", "a"),), 1.0),
        ("brain_x", (("error_class", "a"),), 1.0),
        ("brain_x", (("Kind", "a"),), 1.0),
        ("brain_x", (("le", "1.0"),), 1.0),
        ("brain_x_bucket", (), 1.0),
        ("brain_x_bucket", (("le", "abc"),), 1.0),
        ("brain_x_bucket", (("le", "nan"),), 1.0),
        ("brain_x", (("kind", "a"), ("kind", "b")), 1.0),
    ],
)
def test_names_and_labels_outside_the_rules_are_dropped(sample: object) -> None:
    body, dropped = render((), [], [sample])
    assert (body, dropped) == ("", 1)


class _Str(str):
    pass


@pytest.mark.parametrize(
    "sample",
    [
        (_Str("brain_x"), (), 1.0),
        ("brain_x", [("kind", "a")], 1.0),
        ("brain_x", (["kind", "a"],), 1.0),
        ("brain_x", (("kind", _Str("a")),), 1.0),
        ("brain_x", ((_Str("kind"), "a"),), 1.0),
        ("brain_x", (), True),
        ("brain_x", (), "1"),
        ("brain_x", (), None),
        ["brain_x", (), 1.0],
        ("brain_x", ()),
        ("brain_x", (), 1.0, 2.0),
        ("brain_x", (("kind",),), 1.0),
        None,
    ],
)
def test_samples_not_of_the_exact_primitive_shape_are_dropped(sample: object) -> None:
    assert render((), [], [sample]) == ("", 1)
    assert metric_samples.checked(sample, metric_samples.COLLECTOR_LABELS) is None


def test_collector_labels_are_wider_than_catalog_labels() -> None:
    sample = ("brain_sources", (("route", "/x"),), 1)
    assert render(DECLARED, [sample], []) == ("", 1)
    body, dropped = render((), [], [("brain_y", (("route", "/x"), ("outcome", "ok")), 1)])
    assert dropped == 0
    assert 'brain_y{outcome="ok",route="/x"} 1' in body


def test_a_catalog_sample_outside_the_declared_families_is_dropped() -> None:
    assert render(DECLARED, [("brain_unknown", (), 1)], []) == ("", 1)


def test_a_collector_never_writes_into_an_operator_family() -> None:
    collected = [
        ("brain_sources", (("connector_type", "web"),), 9),
        ("brain_jobs_bucket", (("le", "1.0"),), 9),
    ]
    body, dropped = render(DECLARED, [], collected)
    assert (body, dropped) == ("", 2)


def test_a_repeated_name_and_label_set_is_written_once() -> None:
    samples = [
        ("brain_x", (("kind", "a"), ("state", "b")), 2),
        ("brain_x", (("state", "b"), ("kind", "a")), 1),
    ]
    body, dropped = render((), [], samples)
    assert dropped == 1
    assert body.count("brain_x{") == 1
    parse(body)


def test_a_plain_sample_named_like_a_histogram_family_is_dropped() -> None:
    samples = [("brain_h", (), 1.0), ("brain_h_bucket", (("le", "+Inf"),), 1.0)]
    body, dropped = render((), [], samples)
    assert dropped == 1
    assert parse(body)["brain_h"].type == "histogram"


def test_nothing_renders_to_the_empty_body() -> None:
    assert render(DECLARED, [], []) == ("", 0)


def test_values_keep_their_type() -> None:
    body, _ = render((), [], [("brain_a", (), 3), ("brain_b", (), 1734567890.25)])
    assert "brain_a 3\n" in body
    assert "brain_b 1734567890.25\n" in body
