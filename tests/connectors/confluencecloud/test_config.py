"""Configuration and credential of the Confluence Cloud source (M06-15 criterion 1). Synthetic."""

from __future__ import annotations

import base64
import logging

import pytest

from brain.connectors.confluencecloud.config import parse_config
from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError
from brain.core.connector_api import ConnectorError, ItemRef, PermissionUnknown

from .server import (
    ACCOUNT,
    BASE,
    GATEWAY,
    TOKEN,
    Cloud,
    checked,
    config,
    small_model,
    source,
)

pytestmark = pytest.mark.anyio

GOOD = config()


def test_the_checked_config() -> None:
    plain = parse_config(GOOD)
    assert (plain.base_url, plain.api_base, plain.separate) == (BASE, BASE, False)
    other = parse_config(config(api=GATEWAY + "/"))
    assert (other.api_base, other.separate) == (GATEWAY, True)
    assert other.api_origin == "https://gateway.example.test"
    assert other.instance == plain.instance == "site.example.test"


@pytest.mark.parametrize(
    "change",
    [
        {"base_url": "http://site.example.test"},
        {"base_url": BASE + "/wiki"},
        {"base_url": BASE + "/"},
        {"base_url": "https://u@site.example.test"},
        {"base_url": BASE + "?a=1"},
        {"base_url": BASE + "#x"},
        {"base_url": 1},
        {"api_base_url": "http://gateway.example.test"},
        {"api_base_url": GATEWAY + "/../x"},
        {"api_base_url": None},
        {"account": "a:b"},
        {"account": "a\nb"},
        {"account": ""},
        {"account": 3},
        {"token_ref": ""},
        {"spaces": []},
        {"spaces": [{"key": "~user"}]},
        {"spaces": [{"key": "ENG"}, {"key": "ENG"}]},
        {"spaces": [{"key": "ENG", "x": 1}]},
        {"spaces": [{"key": "K"}] * 1001},
        {"other": "x"},
        {"token_ref": None},
    ],
)
async def test_a_refused_form_sends_no_request(change: dict[str, object]) -> None:
    raw = {**GOOD, **change}
    with pytest.raises(ConfluenceCloudConfigError):
        parse_config(raw)
    cloud = Cloud(small_model())
    bad = source(cloud, raw=raw)
    for call in (
        checked().discover(bad),
        checked().changes(bad, None),
        checked().fetch(bad, ItemRef("10", "ENG/x")),
    ):
        with pytest.raises(ConnectorError):
            await call
    with pytest.raises(PermissionUnknown):
        await checked().permissions(bad, ItemRef("10", "ENG/x"))
    assert not cloud.sent


async def test_the_credential_goes_to_the_one_origin() -> None:
    cloud = Cloud(small_model(), api=GATEWAY)
    await checked().discover(source(cloud))
    expected = "Basic " + base64.b64encode(f"{ACCOUNT}:{TOKEN}".encode()).decode()
    assert cloud.sent
    for sent in cloud.sent:
        assert sent.url.startswith(GATEWAY + "/wiki/")
        assert ("Authorization", expected) in sent.headers


@pytest.mark.parametrize("path", ["/user/current", "/spaces", "/content/search"])
async def test_a_redirect_is_an_error(path: str, caplog: pytest.LogCaptureFixture) -> None:
    class Redirecting(Cloud):
        def _answer(self, hop, origin, asked, query):  # type: ignore[no-untyped-def]
            if path in asked:
                return 302, (("Location", "https://media.example.test/x"),), b""
            return super()._answer(hop, origin, asked, query)

    cloud = Redirecting(small_model())
    with pytest.raises(ConnectorError) as failure:
        await checked().discover(source(cloud))
    assert not [s for s in cloud.sent if "media.example.test" in s.url]
    assert "CANARY" not in repr(failure.value) + str(failure.value)


async def test_neither_token_nor_account_is_said(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    cloud = Cloud(small_model())
    cloud.fail = {"/spaces": 500}
    with pytest.raises(ConnectorError) as failure:
        await checked().discover(source(cloud))
    cloud.fail = {}
    await checked().discover(source(cloud))
    await checked().permissions(source(cloud), ItemRef("10", "ENG/x"))
    said = str(failure.value) + repr(failure.value) + repr(parse_config(GOOD))
    for record in caplog.records:
        said += record.getMessage() + repr(getattr(record, "fields", None))
    assert "CANARY" not in said
