"""M05-2 criteria 1 and 2: the ``api_url`` setting, URL building and the ``Link`` next check."""

from __future__ import annotations

import pytest

from brain.connectors.github import CallInvalid, ConfigInvalid, GitHubClient
from brain.connectors.github.api_config_policy import (
    ApiBase,
    api_base,
    next_url_ok,
    under_base,
    url,
)
from brain.testing.fake_connector import make_source

from .rest_support import API, GHES, SECRET_NAME, Reads, rig


@pytest.mark.parametrize(
    ("value", "origin", "base"),
    [
        ("https://api.github.com", "https://api.github.com", "https://api.github.com"),
        (
            "https://ghes.example.test/api/v3",
            "https://ghes.example.test",
            "https://ghes.example.test/api/v3",
        ),
        (
            "https://ghes.example.test:8443/api/v3",
            "https://ghes.example.test:8443",
            "https://ghes.example.test:8443/api/v3",
        ),
        ("https://10.0.0.5/api/v3", "https://10.0.0.5", "https://10.0.0.5/api/v3"),
    ],
)
def test_accepted(value: str, origin: str, base: str) -> None:
    assert api_base(value) == ApiBase(origin=origin, base=base)


class Text(str):
    pass


@pytest.mark.parametrize(
    "value",
    [
        None,
        b"https://api.github.com",
        Text("https://api.github.com"),
        ["https://api.github.com"],
        "http://api.github.com",
        "http://ghes.example.test/api/v3",
        "https://api.github.com/",
        "https://ghes.example.test/api/v3/",
        "https://ghes.example.test/api/v4",
        "https://ghes.example.test/v3",
        "https://API.github.com",
        "https://Ghes.example.test/api/v3",
        "HTTPS://api.github.com",
        "Https://api.github.com",
        "https://ghes.example.test:443/api/v3",
        "https://ghes.example.test:0443/api/v3",
        "https://ghes.example.test:/api/v3",
        "https://ghes.example.test:0/api/v3",
        "https://ghes.example.test:65536/api/v3",
        "https://user@ghes.example.test/api/v3",
        "https://user:pass@ghes.example.test/api/v3",
        "https://api.github.com?x=1",
        "https://ghes.example.test/api/v3?x=1",
        "https://api.github.com#frag",
        "https://ghes.example.test/api/v3#frag",
        "https://localhost/api/v3",
        "https://ghes/api/v3",
        "https://api.github.com./",
        "https://api.github.com.",
        "https://ghes.example.test./api/v3",
        "https://ghes.example.test/api%2Fv3",
        "https://ghes%2eexample.test/api/v3",
        "https://ghes.example.test\\api\\v3",
        "https://ghes.example.test/api/v3 ",
        " https://api.github.com",
        "https://ghes.example.test/api /v3",
        "https://ghes.example.test/api/v3\n",
        "https://ghés.example.test/api/v3",
        "https://xn--ghs-9la.example.test/api/v3\u00a0",
        "https://127.1/api/v3",
        "https://010.0.0.5/api/v3",
        "https://10.0.0.256/api/v3",
        "https://[::1]/api/v3",
        "https://[::1]:8443/api/v3",
        "https://-ghes.example.test/api/v3",
        "https://ghes..example.test/api/v3",
        "",
        "https://",
        "https://" + "a" * 300 + ".test",
    ],
)
def test_refused(value: object) -> None:
    with pytest.raises(ConfigInvalid) as raised:
        api_base(value)
    assert raised.value.reason == "api_url"
    assert str(raised.value) == "the GitHub api_url setting is not allowed"


def test_checked_at_construction_without_io() -> None:
    reads = Reads()
    for bad in ("http://api.github.com", "https://api.github.com/", None):
        config: dict[str, object] = {"token_ref": SECRET_NAME}
        if bad is not None:
            config["api_url"] = bad
        with pytest.raises(ConfigInvalid):
            GitHubClient(make_source("github", config, reads.reader()))
    built = rig([])
    assert built.client.api == ApiBase(API, API)
    assert reads.count == 0
    assert built.reads.count == 0
    assert built.transport.asked == []


BASE = api_base(GHES)
GITHUB = api_base(API)


def test_url_building() -> None:
    assert url(GITHUB, ("repositories", 1001)) == "https://api.github.com/repositories/1001"
    assert (
        url(BASE, ("orgs", "synthetic-org", "teams"), (("per_page", 100), ("page", "2")))
        == "https://ghes.example.test/api/v3/orgs/synthetic-org/teams?per_page=100&page=2"
    )
    assert (
        url(GITHUB, ("repositories", 7, "collaborators"), (("affiliation", "all"),))
        == "https://api.github.com/repositories/7/collaborators?affiliation=all"
    )
    assert url(GITHUB, ("a.b_c-d", "Z9")) == "https://api.github.com/a.b_c-d/Z9"


class Segment(str):
    pass


@pytest.mark.parametrize(
    "segment",
    [
        "..",
        ".",
        "a/b",
        "%2e",
        "-x",
        "",
        "a" * 101,
        True,
        False,
        0,
        -1,
        Segment("repositories"),
        ".github",
        "a b",
        "a\tb",
        "a%2fb",
        "a\\b",
        "a?b",
        "a#b",
        "é",
        1.0,
        None,
        2**63,
    ],
)
def test_segments_refused(segment: object) -> None:
    with pytest.raises(CallInvalid) as raised:
        url(GITHUB, ("repositories", segment))
    assert raised.value.reason == "path"


def test_path_must_be_a_non_empty_tuple() -> None:
    for path in ((), ["repositories"], "repositories"):
        with pytest.raises(CallInvalid):
            url(GITHUB, path)


def test_segment_bounds() -> None:
    assert url(GITHUB, ("a" * 100,)).endswith("/" + "a" * 100)
    assert url(GITHUB, (2**63 - 1,)).endswith(str(2**63 - 1))


@pytest.mark.parametrize(
    "query",
    [
        (("Page", "1"),),
        (("PAGE", "1"),),
        (("page", "1&x=2"),),
        (("page", "a=b"),),
        (("page", "a#b"),),
        (("page", "a b"),),
        (("page", "a%20b"),),
        (("page", ""),),
        (("page", True),),
        (("page", -1),),
        (("page", 1.5),),
        (("page", None),),
        (("page", "1"), ("page", "2")),
        (("pa-ge", "1"),),
        (("", "1"),),
        (("a" * 41, "1"),),
        (("page", "a" * 201),),
        (("page",),),
        [("page", "1")],
        (["page", "1"],),
    ],
)
def test_query_refused(query: object) -> None:
    with pytest.raises(CallInvalid) as raised:
        url(GITHUB, ("repositories",), query)
    assert raised.value.reason == "query"


NEXT = "https://ghes.example.test/api/v3/orgs/synthetic-org/teams?per_page=100&page=2"


def test_next_url_check() -> None:
    assert next_url_ok(BASE, NEXT)
    assert next_url_ok(BASE, NEXT.replace("page=2", "page=3"))
    assert next_url_ok(GITHUB, "https://api.github.com/repositories/1/teams?per_page=100&page=9")
    refused = [
        NEXT.replace("ghes.example.test", "other.test"),
        NEXT.replace("ghes.example.test", "ghes.example.test:8443"),
        NEXT.replace("https://", "http://"),
        "https://ghes.example.test/other",
        "https://ghes.example.test/api/v3",
        "https://ghes.example.test/api/v30/orgs",
        "https://ghes.example.test/api/v3/../other",
        "https://ghes.example.test/api/v3/orgs/../../x",
        "https://ghes.example.test/api/v3/./orgs",
        "https://ghes.example.test/api/v3/orgs%2F..%2Fx",
        "https://ghes.example.test/api/v3/orgs%2fx",
        "https://ghes.example.test/api/v3/%2e%2e/x",
        "https://ghes.example.test/api/v3@other.test/x",
        "https://ghes.example.test/api/v3/x@y",
        NEXT + "#frag",
        "https://ghes.example.test/api/v3/x\\y",
        "https://ghes.example.test/api/v3/"
        + "a" * (2049 - len("https://ghes.example.test/api/v3/")),
        "https://ghes.example.test/api/v3/é",
        "https://ghes.example.test/api/v3/a b",
        "",
        "/api/v3/orgs",
        "HTTPS://ghes.example.test/api/v3/orgs",
    ]
    for candidate in refused:
        assert not next_url_ok(BASE, candidate), candidate
    longest = "https://ghes.example.test/api/v3/" + "a" * (
        2048 - len("https://ghes.example.test/api/v3/")
    )
    assert len(longest) == 2048
    assert next_url_ok(BASE, longest)
    assert not next_url_ok(GITHUB, "https://api.github.com.other.test/x")
    assert not next_url_ok(GITHUB, "https://api.github.com:443/x")


@pytest.mark.parametrize(
    ("api_url", "final_url", "accepted"),
    [
        (API, f"{API}/repositories/1", True),
        (API, "https://api.github.com.attacker.test/repositories/1", False),
        (API, "https://api.github.com:8443/repositories/1", False),
        (API, "http://api.github.com/repositories/1", False),
        (API, API, False),
        (API, f"{API}?page=2", False),
        (GHES, f"{GHES}/x", True),
        (GHES, "https://ghes.example.test.attacker.test/api/v3/x", False),
        (GHES, "https://ghes.example.test:8443/api/v3/x", False),
        (GHES, "http://ghes.example.test/api/v3/x", False),
        (GHES, GHES, False),
        (GHES, f"{GHES}evil/x", False),
        (GHES, "https://ghes.example.test/x", False),
        (GHES, "https://ghes.example.test/api/v3", False),
        (GHES, None, False),
    ],
)
def test_under_base(api_url: str, final_url: object, accepted: bool) -> None:
    assert under_base(api_base(api_url), final_url) is accepted
