"""The console's page on the operator app (``docs/work/M13-7.md`` decisions 1 to 5).

The page is the static files of ``src/brain/console/`` (M13-9). They are the same for everybody and
hold no data, so they need no token, and serving them touches no database, directory or secret.

- **An exact list.** :data:`FILES` names every file. They are read once, when the app is built, and
  kept in memory. A request's target is looked up byte for byte as it was sent: no path is built
  from it and nothing in it is decoded, so ``..``, an encoded slash, another case or a trailing
  slash name nothing and get the 404 of an unknown path.
- **Fixed types**, never those of the machine's ``mimetypes``: a page whose scripts have a wrong
  type does not run under ``nosniff``.
- :data:`HEADERS` go on every answer of the app while the console is on. ``brain.operations.app``
  sets them in one place, the API, the errors and the unknown paths included.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

from fastapi import FastAPI, HTTPException, Request, Response

DIRECTORY: Final = Path(__file__).resolve().parents[1] / "console"
INDEX: Final = "index.html"
FILES: Final = (
    INDEX,
    "static/api.js",
    "static/app.js",
    "static/base.css",
    "static/client_text.js",
    "static/confirm_dialog.js",
    "static/controls.css",
    "static/credential_field.js",
    "static/detail_view.js",
    "static/dom.js",
    "static/field_error.js",
    "static/filter_tabs.js",
    "static/form_credentials.js",
    "static/form_doubt.js",
    "static/form_fields.js",
    "static/form_hold.js",
    "static/form_save.js",
    "static/form_view.js",
    "static/format.js",
    "static/icon.svg",
    "static/json_scan.js",
    "static/load.js",
    "static/motion.css",
    "static/motion.js",
    "static/notice_line.js",
    "static/page_header.js",
    "static/references.js",
    "static/request_actions.js",
    "static/request_blocks.js",
    "static/request_card.js",
    "static/request_credentials.js",
    "static/request_decide.js",
    "static/request_job_parts.js",
    "static/request_jobs.js",
    "static/request_offer.js",
    "static/request_parts.js",
    "static/request_problems.js",
    "static/request_proposed.js",
    "static/request_row.js",
    "static/request_shape.js",
    "static/request_text.js",
    "static/request_view.js",
    "static/requests.css",
    "static/requests_count.js",
    "static/requests_view.js",
    "static/review_box.js",
    "static/review_dialog.js",
    "static/runs_table.js",
    "static/sign_in.js",
    "static/source_card.js",
    "static/source_text.js",
    "static/sources_view.js",
    "static/switch_control.js",
    "static/templates.js",
    "static/test_report.js",
    "static/toasts.js",
    "static/views.css",
)
TYPES: Final[Mapping[str, str]] = MappingProxyType(
    {
        ".html": "text/html; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml",
    }
)
# `docs/work/M13-9.md` decision 8, word for word: the page is tested under exactly these.
HEADERS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
            "require-trusted-types-for 'script'; trusted-types 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store",
    }
)


class PageFileUnavailable(Exception):
    """A file of the page cannot be read: the process does not start. Fixed text."""


def _read(name: str) -> bytes:
    failed = False
    data = b""
    try:
        data = (DIRECTORY / name).read_bytes()
    except OSError:
        failed = True
    if failed:  # outside the handler: the error names a path
        raise PageFileUnavailable("a file of the console page cannot be read")
    return data


def load() -> Mapping[bytes, tuple[bytes, str]]:
    """The content and type of each request target that names a file of the page."""
    found = {}
    for name in FILES:
        target = "/" if name == INDEX else f"/{name}"
        found[target.encode("ascii")] = (_read(name), TYPES[Path(name).suffix])
    return MappingProxyType(found)


def add_page_routes(app: FastAPI) -> None:
    """``GET /`` and ``GET /static/<name>``. Reads every file, or raises
    :class:`PageFileUnavailable`."""
    files = load()

    async def page(request: Request) -> Response:
        found = files.get(request.scope.get("raw_path") or b"")
        if found is None:
            raise HTTPException(404)  # the framework's own answer for an unknown path
        content, content_type = found
        return Response(content, headers={"Content-Type": content_type})

    app.add_api_route("/", page, methods=["GET"], response_model=None)
    app.add_api_route("/static/{name:operator_rest}", page, methods=["GET"], response_model=None)
