"""Criterion 13: connector text goes through ``connector_api.text_ok``, called by attribute."""

import pytest

from brain.connectors.web import identity_policy
from brain.connectors.web.config_policy import WebConfigError, parse_config, parse_rules
from brain.connectors.web.dedup_calc import ContentIndex
from brain.connectors.web.url_policy import Refused, WebUrl, normalise
from brain.core import connector_api

MARKER = "ZZ-REFUSED"
BAD_TEXTS = ["a\x00b", "a\ud800b", "a" * 8193]


def config(**override: object) -> dict[str, object]:
    base: dict[str, object] = {
        "seeds": [{"url": "https://site.test/guide/"}],
        "include": [{"host": "site.test", "path_prefix": "/guide/"}],
        "drop_query_params": [{"name": "s"}],
    }
    return {**base, **override}


@pytest.mark.parametrize(
    "raw",
    ["https://site.test/\x00", "https://site.test/\ud800", "https://site.test/" + "a" * 8175],
)
def test_a_raw_url_that_fails_the_predicate_is_refused_text(raw: str) -> None:
    assert len(raw.encode("utf-8", "surrogatepass")) > 0
    assert normalise(raw) == Refused("text")


@pytest.mark.parametrize("bad", BAD_TEXTS)
def test_the_same_texts_in_configuration(bad: str) -> None:
    for broken in (
        config(seeds=[{"url": "https://site.test/" + bad}]),
        config(include=[{"host": bad}]),
        config(include=[{"host": "site.test", "path_prefix": "/" + bad}]),
        config(drop_query_params=[{"name": bad}]),
        config(drop_query_params=[{"prefix": bad}]),
    ):
        with pytest.raises(WebConfigError):
            parse_config(broken)
    with pytest.raises(WebConfigError):
        parse_rules([{"host": bad}])


@pytest.fixture
def marker_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    real = connector_api.text_ok

    def patched(value: object, max_bytes: int) -> bool:
        return real(value, max_bytes) and not (isinstance(value, str) and MARKER in value)

    monkeypatch.setattr(connector_api, "text_ok", patched)


def test_a_patched_predicate_is_seen_everywhere(marker_refused: None) -> None:
    # a copy of the predicate (or a name bound at import time) would not see the patch
    assert normalise(f"https://site.test/{MARKER}") == Refused("text")
    assert isinstance(normalise("https://site.test/ok"), WebUrl)
    with pytest.raises(WebConfigError):
        parse_config(config(seeds=[{"url": f"https://site.test/guide/{MARKER}"}]))
    with pytest.raises(WebConfigError):
        parse_config(config(drop_query_params=[{"name": MARKER}]))
    with pytest.raises(WebConfigError):
        parse_config(config(include=[{"host": "site.test", "path_prefix": f"/{MARKER}"}]))
    with pytest.raises(WebConfigError):
        parse_rules([{"host": MARKER + ".test"}])
    parse_config(config())  # ordinary settings still pass


def test_a_patched_predicate_reaches_the_produced_values(marker_refused: None) -> None:
    page = normalise("https://site.test/ok")
    assert isinstance(page, WebUrl)
    for bad in (f"{MARKER}-id", f"{MARKER}-rev"):
        with pytest.raises(connector_api.InvalidValue):
            identity_policy.change_key("added", bad, "rev", 1)
        with pytest.raises(connector_api.InvalidValue):
            identity_policy.change_key("added", "id", bad, 1)
        with pytest.raises(connector_api.InvalidValue):
            ContentIndex().observe(page, bad)
    other = normalise(f"https://site.test/{MARKER}")
    assert other == Refused("text")


def test_a_produced_value_the_predicate_refuses_is_a_programming_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = normalise("https://site.test/ok")
    assert isinstance(page, WebUrl)
    monkeypatch.setattr(connector_api, "text_ok", lambda value, max_bytes: False)
    for func in (
        identity_policy.external_id,
        identity_policy.canonical_link,
        identity_policy.item_path,
        identity_policy.collection_of,
    ):
        with pytest.raises(connector_api.InvalidValue):
            func(page)
    with pytest.raises(connector_api.InvalidValue):
        WebUrl("https", "site.test", None, "/", None)
