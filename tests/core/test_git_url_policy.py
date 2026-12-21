"""Remote URLs of the mirror store (M05-7 criterion 4): refused before any process starts."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.core.connector_errors import FetchRefused
from brain.core.git_url_policy import remote_url
from tests.core.git_support import RecordingRunner, entry, pinned

pytestmark = pytest.mark.anyio

REFUSED = [
    ("file:///x", ("url", "scheme")),
    ("/x", ("url", "scheme")),
    ("./x", ("url", "scheme")),
    ("git.test:org/repo", ("url", "scheme")),
    ("ext::sh -c x", ("url", "scheme")),
    ("fd::3", ("url", "scheme")),
    ("ssh://git.test/x", ("url", "scheme")),
    ("git://git.test/x", ("url", "scheme")),
    ("https://u@git.test/x", ("url",)),
    ("https://u:p@git.test/x", ("url",)),
    ("https://git.test/x?y", ("url",)),
    ("https://git.test/x#y", ("url",)),
    ("https://git.test/../x", ("url",)),
    ("https://git.test/./x", ("url",)),
    ("https://git.test/-x", ("url",)),
    ("https://git.test//x", ("url",)),
    ("https://git.test/x/", ("url",)),
    ("https://git.test", ("url",)),
    ("https://git.test/", ("url",)),
    ("https://git.test/" + "x" * 2049, ("url",)),
    ("https://git.test/a b", ("url",)),
    ("https://git.test/ä", ("url",)),
    ("--upload-pack=x", ("url",)),
    ("-https://git.test/x", ("url",)),
]


def test_accepted() -> None:
    parsed = remote_url("https://git.test/org/repo.git")
    assert (parsed.scheme, parsed.host, parsed.port) == ("https", "git.test", 443)
    assert remote_url("https://git.test:8443/a/b~c_d.e-f").port == 8443
    # http parses here; whether it is allowed is the remote's question (an allow-list entry).
    assert remote_url("http://git.test/x").scheme == "http"


@pytest.mark.parametrize(("url", "reasons"), REFUSED)
def test_refused_by_policy(url: str, reasons: tuple[str, ...]) -> None:
    with pytest.raises(FetchRefused) as info:
        remote_url(url)
    assert info.value.reason in reasons
    assert url not in str(info.value)


def test_non_str_refused() -> None:
    class Url(str):
        pass

    for bad in (b"https://git.test/x", Url("https://git.test/x"), None, 1):
        with pytest.raises(FetchRefused):
            remote_url(bad)


@pytest.mark.parametrize(("url", "reasons"), [*REFUSED, ("http://git.test/x", ("scheme",))])
async def test_refused_before_any_process(
    url: str, reasons: tuple[str, ...], tmp_path: Path
) -> None:
    runner = RecordingRunner()
    rig = pinned(tmp_path, allow=[entry("git.test", 443)], runner=runner)
    with pytest.raises(FetchRefused) as info:
        await rig.store.sync("r1", url, branches=["main"])
    assert info.value.reason in reasons
    assert runner.calls == []
    assert rig.resolver.calls == []
    assert list(tmp_path.iterdir()) == []
