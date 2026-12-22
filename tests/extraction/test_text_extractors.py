"""Decoding, lines and blocks, and the ``text`` and ``code`` adapters (M07-3 criteria 4 to 6)."""

from __future__ import annotations

import pytest

from brain.config import Settings
from brain.extraction import adapters, line_blocks_calc
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from tests.extraction.adapter_support import (
    document_of,
    encoded,
    lost,
    reason_of,
    rows,
    texts,
)

pytestmark = pytest.mark.anyio

PLAIN = "text/plain"


async def plain(content: bytes) -> list[str]:
    return texts(await document_of(TextExtractor(), content, PLAIN))


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("å".encode(), "å"),
        (b"\xef\xbb\xbf" + "å".encode(), "å"),
        (b"\xff\xfe" + "å ä".encode("utf-16-le"), "å ä"),
        (b"\xfe\xff" + "å ä".encode("utf-16-be"), "å ä"),
        (b"bl\xe5 gr\xf6t", "blå gröt"),
        (b"\xe5\x81", "å\ufffd"),
    ],
)
async def test_each_encoding_decodes(content: bytes, expected: str) -> None:
    assert await plain(content) == [expected]


@pytest.mark.parametrize(
    "content",
    [
        b"a\x00b",
        b"\xff\xfe" + "a\x00".encode("utf-16-le"),
        b"\xff\xfe\x00\xd8",  # a lone surrogate
        b"\xfe\xff\xd8\x00\x00a",
        b"\xff\xfea",  # an odd length
        b"\xef\xbb\xbf\xe5",  # marked as UTF-8 and not UTF-8
    ],
)
async def test_what_is_not_text_is_corrupt(content: bytes) -> None:
    assert await reason_of(TextExtractor(), content, PLAIN) == "corrupt"


async def test_a_charset_parameter_changes_nothing() -> None:
    content = "å\n".encode()
    outputs = {
        await encoded(TextExtractor(), content, media_type)
        for media_type in (PLAIN, f"{PLAIN}; charset=utf-8", f"{PLAIN}; charset=iso-8859-1")
    }
    [only] = outputs
    assert '"text":"å"'.encode() in only


async def test_crlf_and_lf_give_the_same_lines() -> None:
    lf = await document_of(TextExtractor(), b"a\nb\n\nc\n", PLAIN)
    crlf = await document_of(TextExtractor(), b"a\r\nb\r\n\r\nc\r\n", PLAIN)
    assert rows(lf) == rows(crlf)
    assert rows(lf) == [
        ("text", "lines=1-2", None, None, "a\nb"),
        ("text", "lines=4", None, None, "c"),
    ]
    assert lf.keys() == ("lines=1-2#1", "lines=4#1")


@pytest.mark.parametrize("separator", ["\r", "\u2028", "\x0c"])
async def test_other_separators_do_not_end_a_line(separator: str) -> None:
    document = await document_of(TextExtractor(), f"a{separator}b\nc".encode(), PLAIN)
    assert rows(document) == [("text", "lines=1-2", None, None, f"a{separator}b\nc")]


async def test_a_final_carriage_return_without_a_line_feed_is_kept() -> None:
    assert await plain(b"a\r") == ["a\r"]


@pytest.mark.parametrize("content", [b"", b"\n\n", b" \t\n", b"\x0c\n"])
async def test_nothing_but_white_space_gives_no_element(content: bytes) -> None:
    assert await plain(content) == []


async def test_a_block_has_at_most_sixty_lines_and_ends_at_a_blank_line() -> None:
    lines = [f"l{n}" for n in range(1, 62)]
    content = ("\n".join(lines) + "\n \t\nlast\n").encode()
    document = await document_of(TextExtractor(), content, PLAIN)
    assert rows(document) == [
        ("text", "lines=1-60", None, None, "\n".join(lines[:60])),
        ("text", "lines=61", None, None, "l61"),
        ("text", "lines=63", None, None, "last"),
    ]
    assert document.keys() == ("lines=1-60#1", "lines=61#1", "lines=63#1")


async def test_a_line_over_the_element_bound_is_a_part_failure() -> None:
    content = b"before\n" + b"x" * 1_000_001 + b"\nafter\n"
    document = await document_of(TextExtractor(), content, PLAIN)
    assert rows(document) == [
        ("text", "lines=1", None, None, "before"),
        ("text", "lines=3", None, None, "after"),
    ]
    assert lost(document) == [("lines=2", "too_large")]


async def test_a_block_ends_before_it_passes_the_element_bound() -> None:
    content = (b"a" * 600_000 + b"\n") * 2
    document = await document_of(TextExtractor(), content, PLAIN)
    assert [row[1] for row in rows(document)] == ["lines=1", "lines=2"]


BLOCKS = b"a\n\nb\n\nc\n\nd\n\ne\n"


@pytest.mark.parametrize(
    ("bound", "value", "kept", "failure"),
    [
        ("MAX_ELEMENTS", 2, ["a", "b"], "lines=5-9"),
        ("MAX_DOCUMENT_CHARS", 3, ["a", "b", "c"], "lines=7-9"),
        ("LINE_LIMIT", 5, ["a", "b", "c"], "lines=5"),
    ],
)
async def test_the_model_bounds_end_in_one_part_failure(
    monkeypatch: pytest.MonkeyPatch, bound: str, value: int, kept: list[str], failure: str
) -> None:
    monkeypatch.setattr(line_blocks_calc, bound, value)
    document = await document_of(TextExtractor(), BLOCKS, PLAIN)
    assert texts(document) == kept
    assert lost(document) == [(failure, "too_large")]


async def test_too_many_part_failures_end_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(line_blocks_calc, "MAX_ELEMENT_CHARS", 1)
    monkeypatch.setattr(line_blocks_calc, "MAX_PART_FAILURES", 3)
    document = await document_of(TextExtractor(), b"xx\nxx\na\nxx\nb\n", PLAIN)
    assert texts(document) == ["a"]
    assert lost(document) == [
        ("lines=1", "too_large"),
        ("lines=2", "too_large"),
        ("lines=4-5", "too_large"),
    ]


PYTHON = b'"""Synthetic."""\n\nimport sys\n\n\ndef main() -> None:\n    sys.exit()\n'
CSV = b"name,count\nalpha,1\nbeta,2\n"


async def test_a_python_file_and_a_csv_file() -> None:
    code = await document_of(CodeExtractor(), PYTHON, "text/x-python")
    assert rows(code) == [
        ("text", "lines=1", None, None, '"""Synthetic."""'),
        ("text", "lines=3", None, None, "import sys"),
        ("text", "lines=6-7", None, None, "def main() -> None:\n    sys.exit()"),
    ]
    table = await document_of(TextExtractor(), CSV, "text/csv")
    assert rows(table) == [("text", "lines=1-3", None, None, "name,count\nalpha,1\nbeta,2")]


def test_the_media_types() -> None:
    assert TextExtractor().media_types == {"text/plain", "text/csv"}
    assert CodeExtractor().media_types == {
        "application/json", "application/xml", "text/xml", "application/yaml",
        "application/x-yaml", "text/yaml", "text/x-yaml", "application/toml", "text/css",
        "text/javascript", "application/javascript", "application/typescript", "text/x-python",
        "text/x-java-source", "text/x-java", "text/x-kotlin", "text/x-scala", "text/x-go",
        "text/x-rust", "text/x-c", "text/x-c++", "text/x-csharp", "text/x-sql",
        "application/sql", "text/x-shellscript",
    }  # fmt: skip


def test_production_has_the_four_adapters_and_one_per_essence() -> None:
    extractors = adapters.production_extractors(Settings())
    names = ["text", "code", "markdown", "html"]
    essences = ["text/plain", "text/x-python", "text/markdown", "text/html"]
    selected = [extractors.candidates(essence) for essence in essences]
    assert [[item.name for item in found] for found in selected] == [[name] for name in names]
    assert [found[0].version for found in selected] == ["1"] * 4
    claimed = [essence for found in selected for essence in found[0].media_types]
    assert len(claimed) == len(set(claimed))
    assert all(len(extractors.candidates(essence)) == 1 for essence in claimed)
