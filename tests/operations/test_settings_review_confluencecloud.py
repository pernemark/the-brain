"""From where a Confluence Cloud source reads, against the connector's own parser
(``docs/work/M06-16.md`` decision 1 and criterion 5). Pure, no service. Synthetic names only."""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest

from brain.connectors.confluencecloud import config as confluencecloud
from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError
from brain.operations.settings_review_policy import access, addresses
from tests.operations.test_settings_review_policy import AROUND, HOSTS, PORTS, SCHEMES

SITE = "https://site.example.org"
API = "https://gateway.example.net/ex/confluence/site-1"


def settings(**changed: Any) -> dict[str, Any]:
    base = {
        "base_url": SITE,
        "account": "account-CANARY@example.org",
        "token_ref": "cloud_token",
        "spaces": [{"key": "ENG"}],
    }
    return {**base, **changed}


def found(given: dict[str, Any]) -> list[tuple[str, str | None, str, bool]]:
    return [
        (each.use, each.host, each.where, each.understood)
        for each in addresses("confluencecloud", given)
    ]


def test_without_an_api_address_the_credential_goes_to_the_base_url() -> None:
    assert found(settings()) == [("read", "site.example.org", "settings.base_url", True)]


def test_with_an_api_address_the_credential_goes_there_and_the_base_url_is_a_link() -> None:
    assert confluencecloud.parse_config(settings(api_base_url=API)).api_origin == (
        "https://gateway.example.net"
    )
    assert found(settings(api_base_url=API)) == [
        ("read", "gateway.example.net", "settings.api_base_url", True),
        ("link", "site.example.org", "settings.base_url", True),
    ]


@pytest.mark.parametrize(
    "value",
    [None, "", 7, True, [API], "http://gateway.example.net/x", "gateway.example.net", SITE + "?a"],
    ids=repr,
)
def test_an_api_address_the_connector_refuses_is_read_and_not_understood(value: object) -> None:
    """``base_url`` does not step in: nothing is then known of where the credential goes."""
    given = settings(api_base_url=value)
    with pytest.raises(ConfluenceCloudConfigError):
        confluencecloud.parse_config(given)
    read = [each for each in found(given) if each[0] == "read"]
    assert [(where, understood) for _, _, where, understood in read] == [
        ("settings.api_base_url", False)
    ]


ENDS = (
    "",
    "/",
    "//",
    "/ex/confluence/site-1",
    "/ex/confluence/site-1/",
    "/ex//confluence",
    "/ex/./confluence",
    "/ex/..",
    "/%41",
    "/a b",
    "/a,b;c=d",
    "/\u00e4",
    "?q=1",
    "#x",
    "/" + "x" * 90,
    "/" + "x" * 130,
    "/" + "a/" * 40,
)


def test_the_review_understands_exactly_what_the_connector_takes() -> None:
    taken = refused = 0
    for scheme, host, port, end, (before, after) in itertools.product(
        SCHEMES, HOSTS, PORTS, ENDS, AROUND
    ):
        given = settings(api_base_url=f"{before}{scheme}://{host}{port}{end}{after}")
        try:
            parsed = confluencecloud.parse_config(given)
        except ConfluenceCloudConfigError:
            parsed = None
        (read,) = [each for each in addresses("confluencecloud", given) if each.use == "read"]
        if host in ("0xC0000207", "192.0.2"):  # taken, and the platform's fetcher refuses it
            assert not read.understood
        elif parsed is None:
            refused += 1
            assert not read.understood, given["api_base_url"]
        else:
            taken += 1
            assert read.understood, given["api_base_url"]
            assert f"https://{read.host}" + ("" if read.port == 443 else f":{read.port}") == (
                parsed.api_origin
            )
    assert taken >= 100
    assert refused >= 1_000


def test_the_account_is_in_no_answer_of_the_review() -> None:
    for given in (settings(), settings(api_base_url=API), settings(api_base_url="x")):
        shown = [each.as_dict() for each in addresses("confluencecloud", given)]
        assert "CANARY" not in json.dumps([shown, access("confluencecloud", given)])
    assert access("confluencecloud", settings()) == []
