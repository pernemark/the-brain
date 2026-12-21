"""Errors raised by the relationship store. Messages are fixed text and never hold a value."""

from __future__ import annotations


class RelationshipsError(Exception):
    """A relationship store call was refused."""


class InvalidClaim(RelationshipsError):
    """An argument failed validation, or names a row that cannot exist; nothing was written."""


class StoreBusy(RelationshipsError):
    """A write lost its race (lock or serialisation failure) more often than it is retried."""
