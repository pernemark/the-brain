"""SQL text to statements with their line ranges (M09-6, spec D10, D11).

The bytes are bounded before decoding, the tokens and statements before any statement is parsed.
Tokenizing is lexical only: nothing is parsed, executed or sent anywhere. A ``sqlglot`` error is
replaced by a :class:`ParseRefused` with fixed text and raised outside the ``except`` block, so
neither its ``__cause__`` nor its ``__context__`` holds a byte of the input.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass

from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import SqlglotError
from sqlglot.tokens import Token, TokenType  # type: ignore[attr-defined]

from brain.extraction import LineAnchor
from brain.references.errors import ParseRefused

MAX_SQL_BYTES = 262_144
MAX_SQL_TOKENS = 60_000
MAX_SQL_STATEMENTS = 2_000
_BOM = "\ufeff"
_NEWLINE = re.compile("\n")
CAUGHT = (SqlglotError, RecursionError, ValueError, TypeError, KeyError, IndexError, AttributeError)


class Lines:
    """Line numbers from character offsets: ``\\n`` ends a line, a lone ``\\r`` does not."""

    def __init__(self, text: str) -> None:
        self._ends = [m.start() for m in _NEWLINE.finditer(text)]

    def line(self, offset: int) -> int:
        return bisect_left(self._ends, offset) + 1


@dataclass(frozen=True, slots=True)
class Statement:
    """The tokens of one statement (no semicolon), where it starts and the lines it spans."""

    tokens: list[Token]
    start: int
    anchor: LineAnchor


@dataclass(frozen=True, slots=True)
class Document:
    text: str
    lines: Lines
    statements: list[Statement]


def decode(data: object) -> str:
    """The text of ``data``; refuses a non-``bytes`` or too long value, bytes that are not UTF-8
    and text with a NUL."""
    if type(data) is not bytes or len(data) > MAX_SQL_BYTES:
        raise ParseRefused("too_large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None or "\x00" in text:
        raise ParseRefused("not_text")
    return text[1:] if text.startswith(_BOM) else text


def _tokenize(text: str) -> list[Token] | None:
    try:
        return Postgres().tokenize(text)
    except CAUGHT:
        return None


def read_statements(data: object) -> Document:
    """Decode, tokenize and split ``data`` (M09-6 criteria 3 and 4)."""
    text = decode(data)
    tokens = _tokenize(text)
    if tokens is None:
        raise ParseRefused("not_sql")
    if len(tokens) > MAX_SQL_TOKENS:
        raise ParseRefused("too_many_tokens")
    lines = Lines(text)
    statements: list[Statement] = []
    run: list[Token] = []
    for token in [*tokens, None]:
        if token is not None and token.token_type != TokenType.SEMICOLON:
            run.append(token)
        elif run:
            anchor = LineAnchor(lines.line(run[0].start), lines.line(run[-1].end))
            statements.append(Statement(run, run[0].start, anchor))
            run = []
            if len(statements) > MAX_SQL_STATEMENTS:
                raise ParseRefused("too_many_statements")
    return Document(text, lines, statements)
