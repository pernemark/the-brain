"""The synthetic inputs of the linear-time and event-loop tests (M07-3 criteria 9 and 10)."""

from __future__ import annotations

KIB = 1024
MIB = 1024 * KIB


def _repeated(unit: str, size: int, head: str = "") -> bytes:
    return (head + unit * ((size - len(head)) // len(unit))).encode()


def _lines(size: int) -> dict[str, bytes]:
    return {
        "short lines": _repeated("ab\n", size),
        "blank lines": _repeated("\n", size),
        "one line": _repeated("abcd ", size),
    }


def _markdown(size: int) -> dict[str, bytes]:
    return {
        **_lines(size),
        "opening fences": _repeated("```\n", size),
        "headings": _repeated("# x\n", size),
        "one long paragraph": _repeated("a\n", size - 4) + b"===\n",
        "setext": _repeated("a\n===\n", size),
    }


def _html(size: int) -> dict[str, bytes]:
    return {
        "short lines": _repeated("ab\n", size),
        "one line": _repeated("abcd ", size),
        "unclosed tags": _repeated("<a ", size),
        "tag runs": _repeated("<a", size),
        "unclosed quote": _repeated("x", size, '<a b="'),
        "comment": _repeated("x-", size, "<!--"),
        "script": _repeated("x</", size, "<script>"),
        "paragraphs": _repeated("<p>a</p>\n", size),
        "ampersands": _repeated("&", size),
        "references": _repeated("&amp;", size),
        "leading breaks": _repeated("<br> ", size - 1) + b"x",
        "trailing breaks": _repeated("<br> ", size, "x"),
        "bogus closers": _repeated("</ ", size),
    }


def shapes(adapter: str, size: int) -> dict[str, bytes]:
    if adapter == "markdown":
        return _markdown(size)
    if adapter == "html":
        return _html(size)
    return _lines(size)
