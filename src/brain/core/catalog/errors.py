"""Errors raised by the catalog. Messages name no content, path, principal or hash."""

from __future__ import annotations


class CatalogError(Exception):
    """A catalog write was refused. The message is fixed text: it carries no stored values."""


class InvalidInput(CatalogError):
    """An argument failed validation before anything was written."""


class UnknownAsset(CatalogError):
    """The asset id does not exist."""


class SourceConflict(CatalogError):
    """A source with this name exists with a different connector type."""


class SourceRemoved(SourceConflict):
    """The operator removed the source with this name or id; it is never revived."""


class RevisionConflict(CatalogError):
    """A fetched revision was seen again with a different content hash."""
