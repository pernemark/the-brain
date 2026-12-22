"""``parse_sql``: table and column references from the bytes of one SQL migration (M09-6).

A file is parsed alone, as PostgreSQL SQL: no other migration or database is read, nothing is
executed and the text is never handed to code that evaluates it (spec D11). Each statement is
parsed by itself with a bounded parser; one that fails is dropped and counted, and ``sqlglot``
errors never leave this module, so no byte of the input is in an exception or a log record.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres

from brain.references.reference import MAX_REFERENCES, Parsed, Reference
from brain.references.sql_policy import sets_search_path
from brain.references.sql_statement import StatementReader
from brain.references.sql_tokens import (
    CAUGHT,
    MAX_SQL_BYTES,
    MAX_SQL_STATEMENTS,
    MAX_SQL_TOKENS,
    Lines,
    Statement,
    read_statements,
)

MAX_STATEMENT_NODES = 10_000
__all__ = [
    "MAX_SQL_BYTES",
    "MAX_SQL_STATEMENTS",
    "MAX_SQL_TOKENS",
    "MAX_STATEMENT_NODES",
    "parse_sql",
]
_Found = list[tuple[int, int, Reference]]


def _read(
    text: str, lines: Lines, statement: Statement, *, schema_known: bool
) -> tuple[_Found, dict[str, int]]:
    """References and drop counts of one statement, or one ``statement`` or ``unsupported``
    drop; a failure anywhere in the statement drops all of it."""
    reader = StatementReader(lines, statement, schema_known=schema_known)
    try:
        parser = Postgres().parser(error_message_context=0, max_nodes=MAX_STATEMENT_NODES)
        trees = [tree for tree in parser.parse(statement.tokens, text) if tree is not None]
        if any(isinstance(tree, exp.Command) for tree in trees):
            return [], {"unsupported": 1}
        for tree in trees:
            reader.read(tree)
    except CAUGHT:
        return [], {"statement": 1}
    return sorted(reader.found, key=lambda item: item[:2]), reader.dropped


def parse_sql(data: bytes) -> Parsed:
    """References of one SQL migration in document order, each distinct one once (M09-6).

    Refuses with :class:`ParseRefused`, and never raises another exception type, a document that
    is not ``bytes`` or is too large, is not UTF-8 text, cannot be tokenized or has too many
    tokens or statements.
    """
    document = read_statements(data)
    seen: dict[Reference, None] = {}
    dropped: dict[str, int] = {}
    schema_known = True
    for statement in document.statements:
        if sets_search_path([t.text.lower() for t in statement.tokens[:3]]):
            schema_known = False
            continue
        found, counts = _read(document.text, document.lines, statement, schema_known=schema_known)
        for reason, count in counts.items():
            dropped[reason] = dropped.get(reason, 0) + count
        for _, _, ref in found:
            seen.setdefault(ref, None)
    truncated = len(seen) > MAX_REFERENCES
    references = tuple(seen)[:MAX_REFERENCES]
    return Parsed(references, tuple(sorted(dropped.items())), truncated)
