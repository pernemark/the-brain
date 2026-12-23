"""The page's files, without a browser (``docs/work/M13-9.md`` criterion 1)."""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

import pytest

from brain.testing import services
from tests.console.stub import HEADERS, PAGE

ROOT = PAGE.parents[2]
FILES = sorted(path for path in PAGE.rglob("*") if path.is_file())
SUFFIXES = {".html", ".css", ".js", ".svg"}
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
# What decision 7 forbids in a script, and the storage names of decision 4.
FORBIDDEN = {
    "HTML from a string": r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser"
    r"|createContextualFragment|setHTML|srcdoc|parseHTML",
    "code from a string": r"\beval\s*\(|\bFunction\s*\(|javascript:"
    r"|set(?:Timeout|Interval)\s*\(\s*[\"'`]",
    "an attribute that is not a literal": r"setAttribute(?:NS|Node)?\s*\((?!\s*[\"'])",
    "a style or handler attribute": r"setAttribute\s*\(\s*[\"']"
    r"(?:style|on\w+|src|href|srcdoc)[\"']",
    "a style element": r"[\"']style[\"']|cssText|adoptedStyleSheets|insertRule",
    "storage": r"localStorage|sessionStorage|indexedDB|\.cookie\b|cookieStore|\bcaches\b"
    r"|pushState|serviceWorker",
    "a name on window": r"\b(?:window|globalThis|self)\.\w+\s*=[^=]",
    "another way to send": r"XMLHttpRequest|sendBeacon|WebSocket|EventSource|\bimport\s*\(",
    "a message in the console": r"\bconsole\.\w+\s*\(",
}
STYLE_FORBIDDEN = {"another file or a font": r"@import|@font-face|url\(|image-set\("}
URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'`<>)]*", re.IGNORECASE)
EXAMPLE_HOST = re.compile(r"https://(?:[a-z]+\.)*example\.(?:org|com|net)(?:/|$)")


def script_problems(name: str, text: str) -> list[str]:
    found = [what for what, pattern in FORBIDDEN.items() if re.search(pattern, text)]
    if name != "api.js" and re.search(r"\bfetch\s*\(", text):
        found.append("a request outside api.js")
    for url in URL.findall(text):
        if name != "templates.js" or EXAMPLE_HOST.match(url) is None:
            found.append("an absolute URL")
    return found


def style_problems(text: str) -> list[str]:
    found = [what for what, pattern in STYLE_FORBIDDEN.items() if re.search(pattern, text, re.I)]
    return found + ["an absolute URL" for _ in URL.findall(text)]


class _Document(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.found: list[str] = []
        self.addresses: list[str] = []
        self._script = False
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = dict(attrs)
        self._script = tag == "script"
        if tag == "script" and not names.get("src"):
            self.found.append("an inline script")
        if tag in ("style", "iframe", "object", "embed", "base", "form"):
            self.found.append(f"a {tag} element")
        for name, value in attrs:
            if name == "style" or name.startswith("on"):
                self.found.append(f"the attribute {name}")
            if name in ("src", "href", "action", "srcset"):
                self.addresses.append(value or "")
                if "://" in (value or "") or (value or "").startswith("/"):
                    self.found.append("an absolute URL")

    def handle_data(self, data: str) -> None:
        if self._script and data.strip():
            self.found.append("an inline script")
        if URL.search(data):
            self.found.append("an absolute URL")

    def handle_endtag(self, tag: str) -> None:
        self._script = False


def of(suffix: str) -> Iterator[Path]:
    return (path for path in FILES if path.suffix == suffix)


def test_only_page_files_and_each_is_short() -> None:
    assert [path for path in FILES if path.suffix not in SUFFIXES] == []
    names = {path.relative_to(PAGE).as_posix() for path in FILES}
    assert {"index.html", "static/app.js", "static/api.js", "static/icon.svg"} <= names
    for path in FILES:
        assert path.parent in (PAGE, PAGE / "static"), path
        assert len(path.read_text(encoding="utf-8").splitlines()) < 300, path


def test_the_document_has_nothing_inline_and_names_its_files() -> None:
    document = _Document((PAGE / "index.html").read_text(encoding="utf-8"))
    assert document.found == []
    assert document.addresses
    for address in document.addresses:
        assert (PAGE / address).is_file(), address


def test_scripts_and_styles_hold_nothing_forbidden() -> None:
    for path in of(".js"):
        assert script_problems(path.name, path.read_text(encoding="utf-8")) == [], path
    for path in of(".css"):
        assert style_problems(path.read_text(encoding="utf-8")) == [], path


def test_the_icon_is_only_shapes() -> None:
    for path in of(".svg"):
        text = path.read_text(encoding="utf-8")
        assert URL.findall(text) == [SVG_NAMESPACE]
        assert re.search(r"<script|<style|<image|<foreignObject|href|\son\w+=|style=", text) is None


@pytest.mark.parametrize(
    "snippet",
    [
        "element.innerHTML = value;",
        "element.insertAdjacentHTML('beforeend', value);",
        "document.write(value);",
        "new DOMParser();",
        "eval(value);",
        "new Function('return 1');",
        "setTimeout('run()', 1);",
        "element.setAttribute(name, value);",
        "element.setAttribute('style', 'color: red');",
        "element.setAttribute('onclick', value);",
        "document.createElement('style');",
        "sessionStorage.setItem('a', value);",
        "document.cookie = value;",
        "history.pushState(value, '');",
        "window.token = value;",
        "new XMLHttpRequest();",
        "navigator.sendBeacon('x');",
        "console.log(value);",
        "fetch('api/sources');",
        "const at = 'https://docs.example.org/';",
    ],
)
def test_the_script_rules_find(snippet: str) -> None:
    assert script_problems("other.js", snippet) != []


def test_the_other_rules_find() -> None:
    assert script_problems("templates.js", "'https://wiki.real-host.test/'") == ["an absolute URL"]
    assert script_problems("templates.js", "'https://example.org.other.test/'") != []
    assert script_problems("templates.js", "'https://wiki.example.org'") == []
    for style in (
        "@import 'x.css';",
        "@font-face { font-family: x; }",
        "a { background: url(x.png); }",
        "a { background: image-set('x.png' 1x); }",
    ):
        assert style_problems(style) != [], style
    for document in (
        "<script>run()</script>",
        "<style>a {}</style>",
        "<p style='color: red'>",
        "<p onclick='run()'>",
        "<link href='https://example.org/x.css'>",
        "<script src='/static/app.js'></script>",
    ):
        assert _Document(document).found != [], document


def test_the_stub_sends_the_policy_of_the_work_item() -> None:
    text = (ROOT / "docs" / "work" / "M13-9.md").read_text(encoding="utf-8")
    for name, value in HEADERS.items():
        assert f"{name}: {value}" in text


def test_a_built_wheel_contains_the_files(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        if services.in_ci():
            pytest.fail("uv is not on PATH")
        pytest.skip("uv is not on PATH")
    # `uv sync` put the build backend in uv's cache; `--offline` keeps the build off the network.
    subprocess.run(
        [uv, "build", "--wheel", "--offline", "--out-dir", str(tmp_path), str(ROOT)],
        check=True,
        capture_output=True,
    )
    (wheel,) = tmp_path.glob("*.whl")
    names = set(zipfile.ZipFile(wheel).namelist())
    assert {f"brain/console/{path.relative_to(PAGE).as_posix()}" for path in FILES} <= names
