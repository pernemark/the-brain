"""Helpers of the listed-link tests (``docs/work/M12-106.md``). Synthetic data only."""

from __future__ import annotations

from typing import Any

from tests.core.engine_support import Rig

MOVED = "https://example.invalid/moved/a"


def lists_links(rig: Rig) -> None:
    rig.backend.lists_links = True


async def links(rig: Rig, ext: str) -> tuple[str, str]:
    """The stored link of the asset and of its current revision."""
    found = await rig.one(
        "SELECT a.canonical_url, r.canonical_url FROM assets a "
        "JOIN asset_revisions r ON r.id = a.current_revision_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return found[0], found[1]


async def revision_links(rig: Rig, ext: str) -> list[tuple[Any, ...]]:
    """(source_revision, link, history) of every revision, oldest first."""
    return await rig.rows(
        "SELECT r.source_revision, r.canonical_url, r.link_history FROM asset_revisions r "
        "JOIN assets a ON a.id = r.asset_id WHERE a.source_id = %s AND a.external_id = %s "
        "ORDER BY r.fetched_at, r.id",
        rig.source_id,
        ext,
    )


def usual(ext: str) -> str:
    return f"https://example.invalid/items/{ext}"
