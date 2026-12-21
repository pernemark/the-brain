"""Errors of the references package. Every error carries fixed text only: never document text,
a target or a candidate (spec D11)."""

from __future__ import annotations

# The reasons a whole document is refused. Empty in M09-3, which never refuses a document;
# M09-4 adds the first.
REFUSAL_REASONS: frozenset[str] = frozenset()


class InvalidReference(ValueError):
    """A reference, a parse result or an argument of the parser is not valid."""


class ParseRefused(Exception):
    """A parser refused a whole document. ``reason`` is in ``REFUSAL_REASONS``."""

    def __init__(self, reason: str) -> None:
        if type(reason) is not str or reason not in REFUSAL_REASONS:
            raise InvalidReference("refusal reason is not valid")
        super().__init__("the document was refused")
        self.reason = reason
