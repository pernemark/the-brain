"""Media types from a fixed table (``docs/work/M04-6.md`` criterion 15)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from brain.connectors.files import media_policy

PACKAGE = Path(media_policy.__file__).parent


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.txt", "text/plain"),
        ("A.TXT", "text/plain"),
        ("notes.Md", "text/markdown"),
        ("page.htm", "text/html"),
        ("report.PDF", "application/pdf"),
        (
            "deck.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        ("scan.TIFF", "image/tiff"),
        ("photo.jpeg", "image/jpeg"),
        ("archive.tar.gz", "application/octet-stream"),
        ("noextension", "application/octet-stream"),
        (".txt", "application/octet-stream"),
        ("trailing.", "application/octet-stream"),
        ("x.T\u0130XT", "application/octet-stream"),  # only ASCII letters are lower-cased
        ("bad\udcff.csv", "text/csv"),
    ],
)
def test_lookup(name: str, expected: str) -> None:
    assert media_policy.media_type(name) == expected


def test_the_table_covers_the_required_extensions() -> None:
    required = "txt md html htm csv json xml pdf rtf doc docx xls xlsx ppt pptx odt ods odp"
    for extension in (*required.split(), "png", "jpg", "jpeg", "tif", "tiff"):
        assert extension in media_policy.TABLE


def test_no_module_of_the_package_uses_mimetypes() -> None:
    for path in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert all(a.name != "mimetypes" for a in node.names), path.name
            if isinstance(node, ast.ImportFrom):
                assert node.module != "mimetypes", path.name
