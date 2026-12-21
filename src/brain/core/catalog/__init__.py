"""The catalog: sources, collections, assets, revisions, the change log and permission evidence.

Writes are idempotent (spec D8) and take an open ``psycopg.AsyncConnection``; each public write
runs in its own transaction (a savepoint when the caller already has one). Nothing here decides who
may see content: evidence is stored as reported and read only by ``brain.permissions`` (ADR 0003).
"""

from brain.core.catalog import (
    assets,
    checkpoints,
    errors,
    evidence,
    failures,
    revisions,
    runs,
    snapshot,
    sources,
)
from brain.core.catalog.errors import CatalogError

__all__ = [
    "CatalogError",
    "assets",
    "checkpoints",
    "errors",
    "evidence",
    "failures",
    "revisions",
    "runs",
    "snapshot",
    "sources",
]
