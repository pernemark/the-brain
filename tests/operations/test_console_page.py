"""The page's files on the operator app and the headers of every answer (``docs/work/M13-7.md``
criteria 1 and 2). The same over a socket is in ``tests/worker/test_console_process.py``. Real
PostgreSQL, synthetic data."""

from __future__ import annotations

import json
import mimetypes
import shutil
from pathlib import Path

import httpx
import pytest

from brain.operations import console_page
from brain.operations.app import create_operator_app
from brain.operations.console_page import PageFileUnavailable
from tests.console.stub import HEADERS, PAGE, TYPES
from tests.operations.console_support import LIST, UNKNOWN
from tests.operations.console_write_support import Bench
from tests.operations.support import NOW, settings

pytestmark = pytest.mark.anyio
SIX = {name.lower() for name in HEADERS}


async def send(app: object, method: str, path: str, **more: object) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **more)  # type: ignore[arg-type]


def checked(response: httpx.Response) -> httpx.Response:
    """Each of the six headers is there once, with its exact value."""
    found = [each for each in response.headers.multi_items() if each[0] in SIX]
    assert sorted(found) == sorted((name.lower(), value) for name, value in HEADERS.items())
    return response


# --- criterion 1: the files -----------------------------------------------------------------------


def test_the_list_is_what_the_directory_holds() -> None:
    """M13-12 and later page items: a file added or renamed there is added or renamed in
    ``console_page.FILES`` too."""
    held = sorted(path.relative_to(PAGE).as_posix() for path in PAGE.rglob("*") if path.is_file())
    assert sorted(console_page.FILES) == held
    assert len(set(console_page.FILES)) == len(console_page.FILES)
    assert dict(console_page.HEADERS) == HEADERS


async def test_every_file_is_served_as_it_is_with_a_fixed_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_, **__: (None, None))
    monkeypatch.setattr(mimetypes, "types_map", {})
    app = create_operator_app(settings(), connector_types=[])
    for name in console_page.FILES:
        response = checked(await send(app, "GET", "/" if name == "index.html" else f"/{name}"))
        assert response.status_code == 200
        assert response.content == (PAGE / name).read_bytes()
        assert response.headers.get_list("content-type") == [TYPES[Path(name).suffix]]


async def test_only_what_was_there_at_the_start_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tmp_path / "page"
    shutil.copytree(PAGE, copy)
    (copy / "static" / "unlisted.js").write_text("1")
    monkeypatch.setattr(console_page, "DIRECTORY", copy)
    app = create_operator_app(settings(), connector_types=[])
    (copy / "static" / "later.js").write_text("1")
    kept = (PAGE / "static" / "api.js").read_bytes()
    (copy / "static" / "api.js").write_text("changed")
    for name in ("unlisted.js", "later.js"):
        response = checked(await send(app, "GET", f"/static/{name}"))
        assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})
    assert (await send(app, "GET", "/static/api.js")).content == kept


@pytest.mark.parametrize("fault", ["missing", "a directory"])
def test_a_file_that_cannot_be_read_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    copy = tmp_path / "page"
    shutil.copytree(PAGE, copy)
    (copy / "index.html").unlink()
    if fault == "a directory":
        (copy / "index.html").mkdir()
    monkeypatch.setattr(console_page, "DIRECTORY", copy)
    with pytest.raises(PageFileUnavailable) as info:
        create_operator_app(settings(), connector_types=[])
    assert str(info.value) == "a file of the console page cannot be read"
    assert info.value.__context__ is None
    create_operator_app(settings())  # without the console no file is read


async def test_without_the_console_there_is_no_page_and_no_new_header() -> None:
    app = create_operator_app(settings())
    for path in ("/", "/static/api.js", "/healthz", "/metrics"):
        response = await send(app, "GET", path)
        assert response.status_code == {"/healthz": 200, "/metrics": 401}.get(path, 404)
        found = {name for name, _ in response.headers.multi_items()} & SIX
        assert found == {"cache-control"}


# --- criterion 2: the headers ---------------------------------------------------------------------


async def test_every_kind_of_answer_has_the_headers(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = bench.console.app
    source = await bench.add("wiki", {})
    one = f"{LIST}/{source['id']}"
    good = {"Authorization": f"Bearer {bench.console.token()}"}
    other = {"Authorization": f"Bearer {bench.console.token('user')}"}
    definition = json.dumps(bench.definition("wiki")).encode()
    asked = [
        (200, "GET", "/", {}, b""),
        (200, "GET", "/static/app.js", {}, b""),
        (200, "GET", "/healthz", {}, b""),
        (200, "GET", "/metrics", good, b""),
        (200, "GET", LIST, good, b""),
        (200, "GET", one, good, b""),
        (202, "POST", f"{one}/sync", good, b"{}"),
        (401, "GET", "/metrics", {}, b""),
        (401, "GET", LIST, {}, b""),
        (401, "DELETE", one, {}, b""),
        (403, "GET", "/metrics", other, b""),
        (403, "GET", LIST, other, b""),
        (404, "GET", f"{LIST}/{UNKNOWN}", good, b""),
        (404, "DELETE", f"{LIST}/{UNKNOWN}", good, b""),
        (404, "GET", "/none", {}, b""),
        (404, "GET", "/static/none.js", {}, b""),
        (405, "POST", "/", {}, b""),
        (405, "PATCH", LIST, {}, b""),
        (405, "HEAD", "/static/app.js", {}, b""),
        (409, "POST", LIST, good, definition),
        (413, "POST", LIST, good, b"x" * (300 * 1024)),
        (422, "POST", LIST, good, b"{"),
    ]
    await bench.post(source, "enable")
    for status, method, path, headers, content in asked:
        response = checked(await send(app, method, path, headers=headers, content=content))
        assert response.status_code == status, (method, path, response.text)
    # The refusals of the API are those of `/metrics`, headers included.
    for headers in ({}, other):
        fixed = {**headers, "X-Request-ID": "x"}
        api, metrics = [await send(app, "GET", path, headers=fixed) for path in (LIST, "/metrics")]
        assert (api.content, api.headers.multi_items()) == (
            metrics.content,
            metrics.headers.multi_items(),
        )

    def fails() -> None:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(bench.console.clock, "now", None)  # the read breaks: 503
    assert checked(await send(app, "GET", LIST, headers=good)).status_code == 503
    monkeypatch.setattr(bench.console.clock, "now", NOW)
    app.add_api_route("/fault", fails)
    response = checked(await send(app, "GET", "/fault"))
    assert (response.status_code, response.json()) == (500, {"status": "error"})
